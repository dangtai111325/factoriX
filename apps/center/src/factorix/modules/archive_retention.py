"""Bounded removal of expired catalog objects, without deleting telemetry or audit records."""

from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import execute, execute_rowcount, fetch_all, fetch_one, utcnow

DEFAULT_ARCHIVE_RETENTION_DAYS = 30

# Trusted table and SQL fragments only. Children are deleted after locking their catalog row.
_TARGETS = (
    ("dashboards", "dashboards", "", (
        "DELETE FROM dashboard_revisions WHERE dashboard_id = ANY(:ids)",
    )),
    ("storage_designs", "storage_designs", "", ()),
    ("data_models", "output_groups", "", (
        "DELETE FROM output_deliveries WHERE group_id = ANY(:ids)",
        "DELETE FROM output_group_members WHERE output_group_id = ANY(:ids)",
    )),
    ("signals", "signal_definitions", """
        AND NOT EXISTS (SELECT 1 FROM output_group_members m WHERE m.signal_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM formula_dependencies d WHERE d.dependency_signal_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM model_refs r WHERE r.ref_kind = 'signal' AND r.ref_id = item.id)
    """, (
        "DELETE FROM signal_bindings WHERE signal_id = ANY(:ids)",
        "DELETE FROM formula_dependencies WHERE formula_id IN (SELECT id FROM formula_definitions WHERE signal_id = ANY(:ids))",
        "DELETE FROM formula_definitions WHERE signal_id = ANY(:ids)",
    )),
    ("connections", "connections", """
        AND NOT EXISTS (
            SELECT 1 FROM acquisition_jobs j
            JOIN source_fields f ON f.acquisition_job_id = j.id
            JOIN signal_bindings b ON b.source_field_id = f.id
            WHERE j.connection_id = item.id
        )
    """, (
        "DELETE FROM source_fields WHERE acquisition_job_id IN (SELECT id FROM acquisition_jobs WHERE connection_id = ANY(:ids))",
        "DELETE FROM acquisition_jobs WHERE connection_id = ANY(:ids)",
        "DELETE FROM mapping_definitions WHERE connection_id = ANY(:ids)",
        "DELETE FROM commissioning_jobs WHERE connection_id = ANY(:ids)",
    )),
    ("resources", "resources", """
        AND NOT EXISTS (SELECT 1 FROM resources c WHERE c.parent_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM resource_relations r WHERE r.from_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM signal_definitions s WHERE s.resource_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM output_groups g WHERE g.resource_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM layout_definitions l WHERE l.scope_resource_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM edge_mounts m WHERE m.center_parent_id = item.id)
        AND NOT EXISTS (SELECT 1 FROM model_refs r WHERE r.ref_kind = 'resource' AND r.ref_id = item.id)
    """, (
        "DELETE FROM resource_relations WHERE from_id = ANY(:ids) OR to_id = ANY(:ids)",
    )),
)


async def purge_expired_archives(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    retention_days: int = DEFAULT_ARCHIVE_RETENTION_DAYS,
    batch: int = 200,
    max_batches: int = 10,
) -> dict[str, int]:
    """Delete eligible archived catalog objects in bounded batches, leaving referenced objects alone."""
    counts = dict.fromkeys((name for name, *_ in _TARGETS), 0)
    cutoff = (now or utcnow()) - timedelta(days=max(1, int(retention_days)))
    rollout = await fetch_one(session, "SELECT enabled_at FROM archive_retention_state WHERE id = 1", {})
    if not rollout or rollout["enabled_at"] >= cutoff:
        return counts

    for name, table, guards, children in _TARGETS:
        state = "" if table == "dashboards" else " AND item.status = 'ARCHIVED'"
        async with session.begin_nested():
            for _ in range(max_batches):
                rows = await fetch_all(
                    session,
                    f"SELECT item.id FROM {table} item "
                    f"WHERE item.archived_at < :cutoff {state} {guards} "
                    "ORDER BY item.archived_at, item.id LIMIT :batch FOR UPDATE SKIP LOCKED",
                    {"cutoff": cutoff, "batch": batch},
                )
                if not rows:
                    break
                params = {"ids": [row["id"] for row in rows], "cutoff": cutoff}
                for sql in children:
                    await execute(session, sql, {"ids": params["ids"]})
                deleted = await execute_rowcount(
                    session,
                    f"DELETE FROM {table} item WHERE item.id = ANY(:ids) AND item.archived_at < :cutoff {state}",
                    params,
                )
                if deleted != len(rows):
                    raise RuntimeError(f"Archive purge lost locked {name} rows; rolling back")
                counts[name] += deleted
    return counts
