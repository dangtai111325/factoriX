"""Committed Latest version and content rules for the fenced Live receiver."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.ingestion.notify import NOTIFY_CHANNEL_STREAM, _latest_ids_payloads
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.policy import filter_model_body, is_record_authorized, resolve_effective_mode
from factorix.modules.common import execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import LiveOrderEvidence, LiveSample, live_ordering_key, sample_ordering_key


def live_source_evidence(sample: LiveSample) -> dict[str, Any]:
    """Persist only source evidence; session/frame IDs are not data versions."""
    return {
        "live_version": 1,
        "event_uid": sample.event_uid,
        "source_sequence": sample.sample_seq,
        "acquired_at": sample.acquired_at.isoformat(),
        "sample_hash": canonical_hash(sample.to_dict()),
    }


def newer_live_sample(sample: LiveSample, current: dict[str, Any] | None) -> bool:
    """Reject conflicts; accept exact retransmission as a no-op.

    The caller holds a peer fence and serializes with the legacy materializer.
    At cutover, compare the comparable Edge received timestamp (not its durable seq).
    """
    if current is None:
        return True
    epoch = int(current["origin_epoch"])
    edge_received = current.get("edge_received_time")
    evidence = current.get("source_evidence_json") or {}
    if evidence.get("live_version") != 1:
        if sample.source_epoch != epoch:
            return sample.source_epoch > epoch
        # Legacy rows may lack Edge received evidence. Do not compare Center or event clocks.
        return edge_received is None or sample.received_time >= edge_received
    if not isinstance(edge_received, datetime) or not evidence.get("event_uid") or not evidence.get("sample_hash"):
        raise AppError(409, "LIVE_ORDER_EVIDENCE_MISSING", "Committed Live source ordering evidence is incomplete.")
    incoming = sample_ordering_key(sample)
    previous = live_ordering_key(LiveOrderEvidence(epoch, edge_received, evidence.get("source_sequence"), evidence["event_uid"]))
    if incoming == previous:
        if evidence["sample_hash"] != live_source_evidence(sample)["sample_hash"]:
            raise AppError(409, "LIVE_SAMPLE_CONFLICT", "One Live source version has conflicting contents.")
        return False
    return incoming > previous


async def persist_live_latest(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_id: UUID,
    origin_tenant_id: UUID,
    authorized: Sequence[tuple[UUID, LiveSample, str, str | None]],
    received_at: datetime,
) -> tuple[UUID, ...]:
    """Write a policy-validated batch under an already held writer fence.

    The caller owns the transaction: a complete snapshot and its transport
    activation are committed together. PostgreSQL delivers NOTIFY only on commit.
    """
    if not authorized:
        return ()
    ids = [mapped_id for mapped_id, *_ in authorized]
    if len(ids) != len(set(ids)):
        raise AppError(422, "LIVE_DUPLICATE_SOURCE", "A Live batch contains duplicate mapped source IDs.")
    params = {"tid": tenant_id, "oiid": origin_id, "otid": origin_tenant_id}
    old = await fetch_all(session, """
        SELECT mapped_source_id, origin_installation_id, origin_tenant_id, origin_epoch,
               representation, edge_received_time, source_evidence_json
        FROM replica_latest WHERE tenant_id=:tid AND mapped_source_id=ANY(CAST(:ids AS uuid[]))
        ORDER BY mapped_source_id, representation FOR UPDATE
    """, {**params, "ids": ids})
    previous = {(row["mapped_source_id"], row["representation"]): row for row in old}
    writes: list[dict[str, Any]] = []
    candidates: list[tuple[tuple[str, str], tuple[UUID, LiveSample, str, str | None]]] = []
    for mapped_id, sample, value_type, unit in authorized:
        if sample.source_kind not in {"signal", "model"} or sample.field_path is not None:
            raise AppError(422, "LIVE_INVALID_REPRESENTATION", "Live Latest requires a full signal or model representation.")
        current = previous.get((mapped_id, sample.source_kind))
        if current is not None and (current["origin_installation_id"] != origin_id or current["origin_tenant_id"] != origin_tenant_id):
            raise AppError(409, "LIVE_ORIGIN_CONFLICT", "Mapped Live representation belongs to another origin.")
        if not newer_live_sample(sample, current):
            continue
        writes.append({
            "id": str(mapped_id), "rep": sample.source_kind, "epoch": sample.source_epoch,
            "value_type": value_type, "value_json": {"v": sample.value}, "unit": unit, "quality": sample.quality,
            "event_time": sample.acquired_at.isoformat(),
            "source_time": sample.source_time.isoformat() if sample.source_time else None,
            "edge_received": sample.received_time.isoformat(), "evidence": live_source_evidence(sample),
            "ordering_key": canonical_json([sample.source_epoch, sample.received_time.isoformat(), sample.sample_seq, sample.event_uid]),
        })
        candidates.append(((str(mapped_id), sample.source_kind), (mapped_id, sample, value_type, unit)))
    if not writes:
        return ()
    changed = await fetch_all(session, """
        INSERT INTO replica_latest (
            tenant_id, mapped_source_id, representation, origin_installation_id, origin_tenant_id,
            origin_epoch, value_type, value_json, unit, source_quality, event_time, source_time,
            edge_received_time, center_received_at, center_applied_at, ordering_key, source_evidence_json, updated_at
        )
        SELECT :tid, r.id, r.rep, :oiid, :otid, r.epoch, r.value_type, r.value_json, r.unit, r.quality,
               r.event_time, r.source_time, r.edge_received, :received, :applied, r.ordering_key, r.evidence, :applied
        FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(
            id uuid, rep text, epoch bigint, value_type text, value_json jsonb, unit text, quality text,
            event_time timestamptz, source_time timestamptz, edge_received timestamptz, ordering_key text, evidence jsonb
        )
        ON CONFLICT (tenant_id, mapped_source_id, representation) DO UPDATE SET
            origin_epoch=EXCLUDED.origin_epoch, value_type=EXCLUDED.value_type, value_json=EXCLUDED.value_json,
            unit=EXCLUDED.unit, source_quality=EXCLUDED.source_quality, event_time=EXCLUDED.event_time,
            source_time=EXCLUDED.source_time, edge_received_time=EXCLUDED.edge_received_time,
            center_received_at=EXCLUDED.center_received_at, center_applied_at=EXCLUDED.center_applied_at,
            ordering_key=EXCLUDED.ordering_key, source_evidence_json=EXCLUDED.source_evidence_json,
            updated_at=EXCLUDED.updated_at
        WHERE replica_latest.origin_installation_id=EXCLUDED.origin_installation_id
          AND replica_latest.origin_tenant_id=EXCLUDED.origin_tenant_id
        RETURNING mapped_source_id, representation
    """, {**params, "rows": canonical_json(writes), "received": received_at, "applied": utcnow()})
    if len(changed) != len(writes):
        raise AppError(409, "LIVE_ORIGIN_CONFLICT", "A conflicting origin prevented the complete Live write.")
    changed_keys = {(str(row["mapped_source_id"]), str(row["representation"])) for row in changed}
    committed = [entry for key, entry in candidates if key in changed_keys]
    if committed:
        from factorix.application.replication.live_recording import record_live_managed_samples

        await record_live_managed_samples(session, tenant_id=tenant_id, samples=committed)
    payloads = _latest_ids_payloads(tenant_id, sorted(str(row["mapped_source_id"]) for row in changed
                                                    if row["representation"] == "signal"), [], None, replica=True)
    if payloads:
        await execute(session, "SELECT pg_notify(:channel, payload) FROM unnest(CAST(:payloads AS text[])) AS data(payload)",
                      {"channel": NOTIFY_CHANNEL_STREAM, "payloads": payloads})
    return tuple(row["mapped_source_id"] for row in changed)


def _origin_resource_chain(mapped_id: UUID | None, resources: dict[UUID, dict[str, Any]]) -> list[str]:
    chain: list[str] = []
    seen: set[UUID] = set()
    while mapped_id is not None:
        if mapped_id in seen or mapped_id not in resources:
            raise AppError(409, "LIVE_RESOURCE_SCOPE_CHANGED", "Live source has no active authorized resource path.")
        seen.add(mapped_id)
        node = resources[mapped_id]
        chain.append(str(node["origin_id"]))
        mapped_id = node["mapped_parent_id"]
    return chain


async def authorize_live_samples(
    session: AsyncSession,
    *,
    peer: dict[str, Any],
    catalog_rev: int,
    policy_rev: int,
    samples: Sequence[LiveSample],
    resource_ids: Sequence[str] = (),
    checkpoint: dict[str, Any] | None = None,
) -> list[tuple[UUID, LiveSample, str, str | None]]:
    """Authorize against the same Center transaction that will persist the Live batch."""
    params = {"tid": peer["tenant_id"], "oiid": peer["origin_installation_id"], "otid": peer["origin_tenant_id"]}
    row_locks = "FOR SHARE OF c, f, pt" if samples or checkpoint is not None else ""
    state = await fetch_one(session, f"""
        SELECT c.applied_revision, f.desired_policy_revision, f.applied_policy_revision,
               pt.export_scope_json
        FROM replica_catalog_state c
        JOIN fleet_installations f ON f.tenant_id=c.tenant_id AND f.origin_installation_id=c.origin_installation_id
          AND f.origin_tenant_id=c.origin_tenant_id
        JOIN peer_trust pt ON pt.fleet_installation_id=f.id AND pt.tenant_id=f.tenant_id
          AND pt.peer_installation_id=f.origin_installation_id AND pt.peer_tenant_id=f.origin_tenant_id
        WHERE c.tenant_id=:tid AND c.origin_installation_id=:oiid AND c.origin_tenant_id=:otid
          AND pt.id=:ptid AND pt.key_version=:version AND pt.state IN ('ACTIVE','ROTATING')
          AND pt.revoked_at IS NULL AND (pt.expires_at IS NULL OR pt.expires_at > now())
          AND pt.direction='CENTER_TO_EDGE' AND pt.peer_role='EDGE' AND NOT pt.sync_paused
          AND f.enrollment_state='CONFIRMED' AND NOT f.desired_paused
        {row_locks}
    """, {**params, "ptid": peer["peer_trust_id"], "version": peer["key_version"]})
    if state is None or int(state["applied_revision"]) != catalog_rev or not (
        int(state["desired_policy_revision"]) == int(state["applied_policy_revision"]) == policy_rev
    ):
        raise AppError(409, "LIVE_CATALOG_POLICY_CHANGED", "Live needs an authorized current catalog and policy revision.")
    if not samples and checkpoint is None:
        return []
    policy = await fetch_one(session, """SELECT revision, default_mode, rules_json, origin_installation_id FROM sync_policies
        WHERE tenant_id=:tid AND origin_installation_id=:oiid FOR SHARE""", params)
    if int(policy["revision"] if policy else 1) != policy_rev:
        raise AppError(409, "LIVE_CATALOG_POLICY_CHANGED", "The active Live policy revision changed.")
    epoch_sql = """
        SELECT current_epoch FROM replica_origin_epochs
        WHERE tenant_id=:tid AND origin_installation_id=:oiid AND origin_tenant_id=:otid
        FOR SHARE
    """
    epoch = await fetch_one(session, epoch_sql, params)
    if epoch is None:
        # Serialize even the first transition, when epoch one is still implicit.
        await execute(session, """
            INSERT INTO replica_origin_epochs (tenant_id, origin_installation_id, origin_tenant_id, current_epoch)
            VALUES (:tid, :oiid, :otid, 1)
            ON CONFLICT (tenant_id, origin_installation_id, origin_tenant_id) DO NOTHING
        """, params)
        epoch = await fetch_one(session, epoch_sql, params)
    if epoch is None:
        raise AppError(409, "LIVE_EPOCH_CHANGED", "Live could not lock the current origin epoch.")
    grouped: dict[str, list[UUID]] = {"signal": [], "model": []}
    for sample in samples:
        if sample.source_kind not in grouped or sample.field_path is not None:
            raise AppError(422, "LIVE_INVALID_REPRESENTATION", "Live needs a complete signal or model representation.")
        if sample.source_epoch != int(epoch["current_epoch"]):
            raise AppError(409, "LIVE_EPOCH_CHANGED", "Live sample epoch does not match the current origin epoch.")
        try:
            source = UUID(sample.source_id)
        except ValueError as exc:
            raise AppError(422, "LIVE_INVALID_SOURCE_ID", "Live source must have a canonical ID.") from exc
        grouped[sample.source_kind].append(source)
    sources: dict[tuple[str, UUID], dict[str, Any]] = {}
    for kind, table, columns in (
        ("signal", "replica_signals", "r.data_type, r.unit, r.history_capable"),
        ("model", "replica_models", "'json' AS data_type, NULL AS unit"),
    ):
        if not grouped[kind] and checkpoint is None:
            continue
        # The identity map is append-only. FOR SHARE needs UPDATE privilege,
        # so lock the mutable replica, under the catalog revision lock above.
        rows = await fetch_all(session, f"""
            SELECT m.origin_id, m.center_id, r.mapped_resource_id, {columns}
            FROM replica_identity_map m JOIN {table} r ON r.center_id=m.center_id AND r.tenant_id=m.tenant_id
              AND r.origin_installation_id=m.origin_installation_id AND r.origin_id=m.origin_id
            WHERE m.tenant_id=:tid AND m.origin_installation_id=:oiid AND m.origin_tenant_id=:otid
              AND m.kind=:kind AND (:all_sources OR m.origin_id=ANY(CAST(:ids AS uuid[]))) AND r.accessible AND r.status='ACTIVE'
            ORDER BY m.origin_id LIMIT 5001 FOR SHARE OF r
        """, {**params, "kind": kind, "ids": grouped[kind], "all_sources": checkpoint is not None})
        if len(rows) > 5000:
            raise AppError(413, "LIVE_SCOPE_TOO_LARGE", "Live source scope exceeds the bounded budget.")
        sources.update({(kind, row["origin_id"]): row for row in rows})
    resources = await fetch_all(session, """
        SELECT center_id, origin_id, mapped_parent_id FROM replica_resources
        WHERE tenant_id=:tid AND origin_installation_id=:oiid AND accessible AND status='ACTIVE'
        ORDER BY center_id LIMIT 5001 FOR SHARE
    """, params)
    if len(resources) > 5000:
        raise AppError(413, "LIVE_RESOURCE_SCOPE_TOO_LARGE", "Live resource scope exceeds the bounded catalog budget.")
    resource_by_id = {row["center_id"]: row for row in resources}

    # Paths belong only to this frame's locked catalog. Limit the sum of
    # retained path lengths, even for a chain of thousands of resources.
    paths: dict[UUID | None, list[str]] = {}
    remaining_links = 10_000

    def resource_path(mapped_id: UUID | None) -> list[str]:
        nonlocal remaining_links
        cached = paths.get(mapped_id)
        if cached is not None:
            return cached
        path = _origin_resource_chain(mapped_id, resource_by_id)
        if len(path) <= remaining_links:
            paths[mapped_id] = path
            remaining_links -= len(path)
        return path

    capabilities = []
    allowed_roots = set(resource_ids)
    if checkpoint is not None:
        # A peer cannot narrow the snapshot solely by claiming a smaller scope.
        if checkpoint.get("active_epoch") != int(epoch["current_epoch"]) or checkpoint.get("catalog_rev") != catalog_rev or checkpoint.get("policy_rev") != policy_rev:
            raise AppError(409, "LIVE_SNAPSHOT_COVERAGE", "Snapshot checkpoint revision or epoch is not current.")
        scope_roots = set((state["export_scope_json"] or {}).get("resource_ids") or []) if (state["export_scope_json"] or {}).get("mode") == "SELECTED" else set()
        if allowed_roots != scope_roots:
            raise AppError(409, "LIVE_SNAPSHOT_COVERAGE", "Snapshot root scope differs from the authorized scope.")
        expected: dict[str, set[str]] = {"signal": set(), "model": set()}
        for (kind, source), row in sources.items():
            # Catalog metadata can describe an unbound model. Edge Live requires
            # a resource path for both the checkpoint and every emitted value.
            # Keep its metadata, but never require or authorize its telemetry.
            if row["mapped_resource_id"] is None:
                capabilities.append({"id": str(row["center_id"]), "mode": "LOCAL_ONLY", "streams": []})
                continue
            chain = resource_path(row["mapped_resource_id"])
            mode, history = resolve_effective_mode(
                source_kind=kind, source_id=str(source), resource_id=chain[0] if chain else None,
                ancestor_resource_ids=chain[1:], export_scope=state["export_scope_json"], policy=policy,
            )
            if mode != "LOCAL_ONLY":
                expected[kind].add(str(source))
            streams = [h for h in history if h.startswith(kind + "_")] if mode == "FULL_HISTORY" else []
            if mode == "FULL_HISTORY" and (not streams or not row.get("history_capable", True)):
                mode, streams = "LATEST", []
            capabilities.append({"id": str(row["center_id"]), "mode": mode, "streams": streams})
        verify_snapshot_coverage(checkpoint, samples, expected)
    authorized: list[tuple[UUID, LiveSample, str, str | None]] = []
    for sample in samples:
        row = sources.get((sample.source_kind, UUID(sample.source_id)))
        if row is None or row["mapped_resource_id"] is None:
            raise AppError(403, "LIVE_SOURCE_NOT_AUTHORIZED", "Live source is not in the authorized catalog.")
        chain = resource_path(row["mapped_resource_id"])
        source_id = str(row["origin_id"])
        scope = {"export_scope": state["export_scope_json"], "policy": policy,
                 "resource_id": chain[0] if chain else None}
        if (allowed_roots and not allowed_roots.intersection(chain)) or not is_record_authorized(
            stream_kind=f"latest_{sample.source_kind}", source_kind=sample.source_kind, source_id=source_id,
            ancestor_resource_ids=chain[1:], **scope,
        ):
            raise AppError(403, "LIVE_SOURCE_NOT_AUTHORIZED", "Live source is outside the current export scope.")
        if sample.source_kind == "model":
            if not isinstance(sample.value, dict):
                raise AppError(422, "LIVE_INVALID_MODEL_BODY", "Live model representation requires a JSON object.")
            _, denied = filter_model_body(sample.value, model_id=source_id, ancestors=chain[1:], **scope)
            if denied:
                raise AppError(403, "LIVE_MODEL_FIELD_NOT_AUTHORIZED", "Live model body contains denied fields.")
        authorized.append((row["center_id"], sample, str(row["data_type"]), row["unit"]))
    if capabilities:
        # Publish only the policy of a fully verified, fenced snapshot. History
        # coverage remains evidence from the materializer, including on downgrade.
        await execute(session, """
            INSERT INTO replica_source_capabilities (
                tenant_id, mapped_source_id, policy_revision, effective_mode, history_modes_json, policy_excluded
            )
            SELECT :tid, c.id, :rev, c.mode, c.streams, c.mode='LOCAL_ONLY'
            FROM jsonb_to_recordset(CAST(:caps AS jsonb)) AS c(id uuid, mode text, streams jsonb)
            ORDER BY c.id
            ON CONFLICT (tenant_id, mapped_source_id) DO UPDATE SET
                policy_revision=EXCLUDED.policy_revision, effective_mode=EXCLUDED.effective_mode,
                history_modes_json=EXCLUDED.history_modes_json, policy_excluded=EXCLUDED.policy_excluded,
                updated_at=now()
            WHERE replica_source_capabilities.policy_revision <= EXCLUDED.policy_revision
        """, {"tid": peer["tenant_id"], "rev": policy_rev, "caps": canonical_json(capabilities)})
    return authorized


def verify_snapshot_coverage(checkpoint: dict[str, Any], samples: Sequence[LiveSample], expected: dict[str, set[str]]) -> None:
    """Check both present and missing sets against the receiver's authorized catalog.

    Truncated wire lists carry a digest of the full, independently derived set.
    Missing observations remain missing; they never synthesize a sample or a deletion.
    """
    def fail() -> None:
        raise AppError(409, "LIVE_SNAPSHOT_COVERAGE", "Snapshot coverage differs from the authorized catalog.")

    if checkpoint.get("schema") != "factorix.live.snapshot.checkpoint.v1" or checkpoint.get("coverage") != "FULL_AUTHORIZED_SCOPE":
        fail()
    actual: dict[str, set[str]] = {kind: set() for kind in expected}
    for sample in samples:
        if sample.source_kind not in expected or sample.source_id not in expected[sample.source_kind] or sample.source_id in actual[sample.source_kind]:
            fail()
        actual[sample.source_kind].add(sample.source_id)
    missing = {kind: ids - actual[kind] for kind, ids in expected.items()}
    try:
        metadata = checkpoint["source_id_metadata"]
        for label, sets in (("present", actual), ("missing", missing)):
            declared = checkpoint[f"{label}_source_ids"]
            if set(declared) != set(expected) or set(metadata[label]) != set(expected):
                fail()
            for kind, ids in sets.items():
                ordered = sorted(ids)
                meta = metadata[label][kind]
                if type(meta["count"]) is not int or meta["count"] != len(ordered) or meta["sha256"] != canonical_hash(ordered):
                    fail()
                if meta["truncated"] is not (len(ordered) > 512) or declared[kind] != ordered[:512]:
                    fail()
    except (KeyError, TypeError, AttributeError):
        fail()
