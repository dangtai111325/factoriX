"""Data Model v2 service: CRUD, validation, live preview, duplication, signal catalog and usage.

Models live in ``output_groups`` (``spec_json``, ``sample_ms``, ``state``, ``description``;
``status`` ACTIVE/ARCHIVED). ``model_refs`` indexes every signal/resource a model references
(maintained on save) for usage and impact lookups. Sampling is done by
:mod:`factorix.modules.models_engine`; this module only notifies it after commit.
"""

from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict
from collections.abc import Iterable
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.domain import body as B
from factorix.domain import rules as R
from factorix.application.live.freshness_service import freshness_service
from factorix.modules import models_engine as E
from factorix.modules.model_copy import CopyPlan, plan_digest, retarget_plan, validate_pairs
from factorix.modules.common import as_uuid, audit, execute, execute_rowcount, fetch_all, fetch_one, iso_ms, jsonb, parse_uuid, utcnow
from factorix.platform.errors import AppError

log = logging.getLogger(__name__)

STATES = ("RUNNING", "PAUSED")
MAX_NAME_LEN = 200
MAX_DESCRIPTION_LEN = 2000
MAX_TARGETS = 100
PREVIEW_TTL_S = 300.0
PREVIEW_SESSIONS = 256
SNAPSHOT_LIMIT = 100
_DEFAULT_EMIT = {"republish_ms": None, "max_events": 1000, "snapshot_grace_ms": 0}


class DataModelIn(BaseModel):
    name: str
    description: str = ""
    sample_ms: int = E.DEFAULT_SAMPLE_MS
    state: str = "RUNNING"
    spec: dict[str, Any] = Field(default_factory=B.empty_spec)


class DataModelPatch(BaseModel):
    version: int
    resume_on_save: bool = Field(default=False, strict=True)
    name: str | None = None
    description: str | None = None
    sample_ms: int | None = None
    spec: dict[str, Any] | None = None


class StateChangeIn(BaseModel):
    version: int | None = None


class ArchiveIn(BaseModel):
    version: int = Field(strict=True, gt=0)


class SpecIn(BaseModel):
    spec: dict[str, Any]
    model_id: str | None = None
    session_id: str | None = Field(default=None, max_length=64)


class RetargetPair(BaseModel):
    from_resource_id: str
    to_resource_id: str


class DuplicateIn(BaseModel):
    source_version: int | None = Field(default=None, gt=0)
    expected_plans: dict[str, CopyPlan] | None = None
    name: str | None = None
    retarget: list[RetargetPair] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    source_resource_id: str | None = None
    state: str | None = None
    dry_run: bool = False
    # R4-DM-15: a copy whose references cannot all be re-pointed would keep reading the source
    # machine. With skip_unmatched those targets are not created (reported with skipped: true).
    skip_unmatched: bool = False


# ============================================================================================
# Helpers
# ============================================================================================


def _spec_of(row: dict[str, Any]) -> dict[str, Any]:
    spec = E._json(row.get("spec_json"))
    return spec if isinstance(spec, dict) else B.empty_spec()


def _name(raw: str) -> str:
    name = (raw or "").strip()
    if not name:
        raise AppError(422, "NAME_REQUIRED", "Enter a model name.", field_errors=[{"path": "name", "code": "REQUIRED"}])
    if len(name) > MAX_NAME_LEN:
        raise AppError(422, "NAME_TOO_LONG", f"Names are limited to {MAX_NAME_LEN} characters.", field_errors=[{"path": "name", "code": "TOO_LONG"}])
    return name


def _sample_ms(value: int) -> int:
    if not isinstance(value, int) or not E.MIN_SAMPLE_MS <= value <= E.MAX_SAMPLE_MS:
        raise AppError(
            422,
            "INVALID_SAMPLE_MS",
            f"The sampling rate must be between {E.MIN_SAMPLE_MS} ms and {E.MAX_SAMPLE_MS // 60000} minutes.",
            field_errors=[{"path": "sample_ms", "code": "RANGE"}],
        )
    return value


def _state(value: str | None, default: str = "RUNNING") -> str:
    state = (value or default).upper()
    if state not in STATES:
        raise AppError(422, "INVALID_STATE", "state must be RUNNING or PAUSED.", field_errors=[{"path": "state", "code": "INVALID"}])
    return state


def _description(value: str | None) -> str:
    text = (value or "").strip()
    if len(text) > MAX_DESCRIPTION_LEN:
        raise AppError(422, "DESCRIPTION_TOO_LONG", f"Descriptions are limited to {MAX_DESCRIPTION_LEN} characters.")
    return text


async def _name_taken(session: AsyncSession, tenant_id: UUID, name: str, exclude: UUID | None = None) -> bool:
    row = await fetch_one(
        session,
        """
        SELECT id FROM output_groups
        WHERE tenant_id = :tenant_id AND status <> 'ARCHIVED' AND lower(display_name) = lower(:name)
          AND (CAST(:exclude AS uuid) IS NULL OR id <> CAST(:exclude AS uuid))
        LIMIT 1
        """,
        {"tenant_id": tenant_id, "name": name, "exclude": exclude},
    )
    return row is not None


def _duplicate_name() -> AppError:
    return AppError(409, "DUPLICATE_NAME", "A data model with this name already exists.", field_errors=[{"path": "name", "code": "DUPLICATE"}])


async def _model_row(session: AsyncSession, tenant_id: UUID, model_id: UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await fetch_one(
        session,
        f"""
        SELECT id, tenant_id, display_name, description, sample_ms, state, status, version, spec_json, created_at, updated_at
        FROM output_groups
        WHERE id = :id AND tenant_id = :tenant_id AND status <> 'ARCHIVED'
        {"FOR UPDATE" if lock else ""}
        """,
        {"id": model_id, "tenant_id": tenant_id},
    )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Data model not found.")
    return row


def _spec_error(issues: list[dict[str, Any]]) -> AppError:
    errors = [item for item in issues if item.get("severity", "error") == "error"]
    first = errors[0] if errors else {"message": "The body definition is invalid."}
    return AppError(
        422,
        "INVALID_SPEC",
        f"{len(errors)} problem(s) in the body definition. First: {first.get('path') or 'body'}: {first['message']}",
        field_errors=errors,
    )


def involved(stored: dict[str, Any], catalog: R.Catalog) -> tuple[list[str], list[str], int]:
    """(machine names, machine ids, reference count) of a stored spec.

    A referenced resource counts as its nearest machine (itself or an ancestor), else as itself.
    """
    signals, resources = B.spec_refs(stored)
    owners: list[str] = []
    for sid in sorted(signals):
        sig = catalog.signal(sid)
        if sig is not None:
            owners.append(sig.resource_id)
    owners.extend(sorted(resources))
    machines: dict[str, str] = {}
    for rid in owners:
        res = catalog.resource(rid)
        if res is None:
            continue
        machine = catalog.nearest_of_type(rid, "machine") or res
        machines.setdefault(machine.id, machine.name)
    ordered = sorted(machines.items(), key=lambda item: (item[1].lower(), item[0]))
    return [name for _id, name in ordered], [mid for mid, _name in ordered], len(signals) + len(resources)


async def _write_refs(session: AsyncSession, tenant_id: UUID, model_id: UUID, stored: dict[str, Any]) -> None:
    signals, resources = B.spec_refs(stored)
    await execute(session, "DELETE FROM model_refs WHERE model_id = :id", {"id": model_id})
    pairs = [("signal", s) for s in sorted(signals)] + [("resource", r) for r in sorted(resources)]
    if not pairs:
        return
    await execute(
        session,
        """
        INSERT INTO model_refs (model_id, tenant_id, ref_kind, ref_id)
        SELECT CAST(:model_id AS uuid), CAST(:tenant_id AS uuid), t.kind, t.ref
        FROM unnest(CAST(:kinds AS text[]), CAST(:refs AS uuid[])) AS t(kind, ref)
        ON CONFLICT DO NOTHING
        """,
        {"model_id": model_id, "tenant_id": tenant_id, "kinds": [k for k, _ in pairs], "refs": [UUID(r) for _, r in pairs]},
    )


async def _signal_meta(session: AsyncSession, signal_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    ids = E._uuids(signal_ids)
    if not ids:
        return {}
    rows = await fetch_all(
        session,
        """
        SELECT DISTINCT ON (b.signal_id) b.signal_id, c.id AS connection_id, c.name AS connection_name, c.protocol
        FROM signal_bindings b
        JOIN source_fields f ON f.id = b.source_field_id
        JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
        JOIN connections c ON c.id = j.connection_id
        WHERE b.signal_id = ANY(:ids) AND b.valid_to IS NULL
        ORDER BY b.signal_id, b.enabled DESC, b.valid_from DESC
        """,
        {"ids": ids},
    )
    return {
        str(row["signal_id"]).lower(): {
            "connection_id": str(row["connection_id"]),
            "connection_name": row.get("connection_name"),
            "protocol": row.get("protocol"),
        }
        for row in rows
    }


def _latest_out(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {"body": None, "sampled_at": None, "errors": []}
    errors = E._json(row.get("errors_json"))
    return {"body": row.get("body_text"), "sampled_at": iso_ms(row.get("sampled_at")), "errors": errors if isinstance(errors, list) else []}


async def signal_states(session: AsyncSession, tenant_id: UUID, signal_ids: Iterable[str]) -> dict[str, B.SignalStatus]:
    """Effective status (GOOD / STALE / PAUSED / …, canonical rules of signal_state) of each signal (R4-DM-08)."""
    from sqlalchemy import text as _sa_text
    from sqlalchemy.exc import SQLAlchemyError as _SQLAlchemyError

    from factorix.modules.live_state import get_live_state_provider, record_from_pg_row

    ids = E._uuids(signal_ids)
    if not ids:
        return {}
    rows = await fetch_all(
        session,
        """
        SELECT s.id AS signal_id, s.resource_id, s.data_type, s.unit, s.status AS signal_status, s.expected_interval_ms,
               l.signal_id AS has_obs, l.observation_id, l.value_type, l.quality, l.reason_code,
               l.value_json, l.event_time, l.received_time, l.last_acquired_at, l.last_value_changed_at,
               l.source_time, l.data_epoch, l.source_sequence, l.event_uid, l.config_revision, l.origin, l.updated_at,
               l.last_good_value_json, l.last_good_event_time,
               nb.nullable, nb.enabled, nb.connection_status, nb.connection_id, nb.connection_name, nb.connection_health,
               nb.job_interval_ms
        FROM signal_definitions s
        LEFT JOIN latest_signal_state l ON l.tenant_id = s.tenant_id AND l.signal_id = s.id
        LEFT JOIN LATERAL (
            SELECT COALESCE((f.address_json->>'nullable') = 'true', FALSE) AS nullable, b.enabled,
                   c.status AS connection_status, c.id AS connection_id, c.name AS connection_name,
                   c.health AS connection_health, j.interval_ms AS job_interval_ms
            FROM signal_bindings b
            JOIN source_fields f ON f.id = b.source_field_id
            LEFT JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
            LEFT JOIN connections c ON c.id = j.connection_id
            WHERE b.signal_id = s.id AND b.valid_to IS NULL
            ORDER BY b.enabled DESC, b.valid_from DESC
            LIMIT 1
        ) nb ON TRUE
        WHERE s.tenant_id = :tenant_id AND s.id = ANY(:ids)
        """,
        {"tenant_id": tenant_id, "ids": ids},
    )
    now = utcnow()
    active_epoch = 1
    live_provider = get_live_state_provider() if isinstance(session, AsyncSession) else None
    if isinstance(session, AsyncSession):
        try:
            async with session.begin_nested():
                gen_row = (
                    await session.execute(
                        _sa_text("SELECT active_epoch FROM telemetry_generations WHERE tenant_id = :tenant_id"),
                        {"tenant_id": tenant_id},
                    )
                ).mappings().first()
                if gen_row and gen_row.get("active_epoch") is not None:
                    active_epoch = max(1, int(gen_row["active_epoch"]))
        except _SQLAlchemyError:
            active_epoch = 1

    if live_provider is not None:
        live_provider.set_active_epoch(tenant_id, active_epoch)
        missing_specs = {
            (r["signal_id"] if isinstance(r["signal_id"], UUID) else UUID(str(r["signal_id"]))): r
            for r in rows
            if live_provider.get_entry(
                tenant_id, r["signal_id"] if isinstance(r["signal_id"], UUID) else UUID(str(r["signal_id"]))
            )
            is None
        }
        if missing_specs:
            await live_provider.warm_from_tdengine(
                tenant_id, missing_specs, active_epoch=active_epoch, mark_unverified=True
            )

    out: dict[str, B.SignalStatus] = {}
    for row in rows:
        sid = row["signal_id"] if isinstance(row["signal_id"], UUID) else UUID(str(row["signal_id"]))
        binding_enabled = row.get("enabled") is not False and str(row.get("signal_status") or "ACTIVE") == "ACTIVE"
        conn_paused = str(row.get("connection_status") or "") == "PAUSED"
        row_has_obs = row.get("has_obs") is not None
        row_epoch = int(row.get("data_epoch") or 1)
        if row_has_obs and isinstance(session, AsyncSession) and row_epoch < active_epoch:
            row_has_obs = False

        if live_provider is not None:
            if row_has_obs:
                pg_rec, pg_seq, pg_upd = record_from_pg_row(row, tenant_id=tenant_id)
                post_boot = live_provider.is_verified_in_session(tenant_id, sid) or (
                    pg_upd is not None
                    and pg_upd > live_provider.started_at
                    and pg_rec.last_acquired_at > live_provider.started_at
                )
                live_provider.seed_from_record(
                    pg_rec,
                    source_sequence=pg_seq,
                    restored_unverified=not post_boot,
                    expected_interval_ms=row.get("expected_interval_ms"),
                    null_allowed=bool(row.get("nullable")),
                )
            result = live_provider.evaluate_signal(
                tenant_id,
                sid,
                binding_enabled=binding_enabled,
                expected_interval_ms=row.get("expected_interval_ms"),
                null_allowed=bool(row.get("nullable")),
                connection_paused=conn_paused,
                connection_health=row.get("connection_health"),
                connection_status=row.get("connection_status"),
                active_bindings=1 if binding_enabled else 0,
                now=now,
                connection_id=row.get("connection_id"),
                job_interval_ms=row.get("job_interval_ms"),
            ).evaluation
        else:
            # PostgreSQL fallback (no live cache): same evaluator, same evidence (R2-E C1 / CT-10).
            value_json = E._json(row.get("value_json"))
            good_json = E._json(row.get("last_good_value_json"))
            result = freshness_service().evaluate_latest_row(
                {**row, "signal_id": sid},
                now=now,
                has_observation=row_has_obs,
                binding_enabled=binding_enabled,
                connection_paused=conn_paused,
                raw_value=value_json.get("v") if isinstance(value_json, dict) else None,
                last_good_value=good_json.get("v") if isinstance(good_json, dict) else None,
            )
        out[str(sid).lower()] = B.SignalStatus(
            status=result.effective_status,
            reason=result.reason_code,
            connection_id=str(row["connection_id"]) if row.get("connection_id") else None,
            connection_name=row.get("connection_name"),
        )
    missing_rep = [str(u).lower() for u in ids if str(u).lower() not in out]
    if missing_rep:
        try:
            from factorix.application.replication.adapters import load_replica_latest_states

            rep_states = await load_replica_latest_states(session, tenant_id, [UUID(s) for s in missing_rep])
            for rep in rep_states:
                sid_s = str(rep["signal_id"]).lower()
                provenance = rep.get("provenance") or {}
                out[sid_s] = B.SignalStatus(
                    status=str(rep.get("effective_status") or rep.get("quality") or "UNKNOWN").upper(),
                    reason=rep.get("reason_code"),
                    connection_id=None,
                    connection_name=provenance.get("origin_label") or rep.get("origin_label"),
                )
        except SQLAlchemyError:
            log.warning("Could not load mirrored signal status", exc_info=True)
    return out


async def _quality_of(session: AsyncSession, tenant_id: UUID, compiled: B.CompiledSpec, catalog: R.Catalog) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    states = await signal_states(session, tenant_id, compiled.signal_ids)
    return B.field_qualities(compiled, states, catalog)


async def _strict_issues(session: AsyncSession, tenant_id: UUID, stored: dict[str, Any]) -> list[dict[str, Any]]:
    strict = stored.get("strict")
    if not isinstance(strict, dict):
        return []
    from factorix.application.replication.adapters import strict_origin_issues

    return await strict_origin_issues(session, tenant_id, strict)


def _summary(row: dict[str, Any], catalog: R.Catalog, state_row: dict[str, Any] | None) -> dict[str, Any]:
    stored = _spec_of(row)
    machines, machine_ids, ref_count = involved(stored, catalog)
    return {
        "id": str(row["id"]),
        "name": row["display_name"],
        "description": row.get("description") or "",
        "sample_ms": int(row.get("sample_ms") or E.DEFAULT_SAMPLE_MS),
        "state": row.get("state") or "RUNNING",
        "version": int(row.get("version") or 1),
        "field_count": B.field_count(stored),
        "ref_count": ref_count,
        "machines": machines,
        "machine_ids": machine_ids,
        "created_at": iso_ms(row.get("created_at")),
        "updated_at": iso_ms(row.get("updated_at")),
        "last_sampled_at": iso_ms(state_row.get("sampled_at")) if state_row else None,
        "error_count": int(state_row.get("error_count") or 0) if state_row else 0,
    }


def _changed(session: AsyncSession, tenant_id: UUID, model_id: UUID) -> None:
    E.notify_changed(session, tenant_id, model_id)


# ============================================================================================
# Read
# ============================================================================================


async def list_models(session: AsyncSession, tenant_id: UUID, *, q: str | None = None, state: str | None = None, machine: str | None = None) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        """
        SELECT g.id, g.display_name, g.description, g.sample_ms, g.state, g.version, g.spec_json, g.created_at, g.updated_at,
               s.body_text, s.sampled_at, s.error_count
        FROM output_groups g
        LEFT JOIN model_state s ON s.group_id = g.id
        WHERE g.tenant_id = :tenant_id AND g.status <> 'ARCHIVED'
        ORDER BY lower(g.display_name), g.id
        """,
        {"tenant_id": tenant_id},
    )
    catalog = await E.load_catalog(session, tenant_id)
    needle = (q or "").strip().lower()
    wanted_state = (state or "").strip().upper()
    machine_filter = (machine or "").strip().lower()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = _summary(row, catalog, row if row.get("sampled_at") else None)
        if needle and needle not in item["name"].lower() and needle not in item["description"].lower():
            continue
        if wanted_state and item["state"] != wanted_state:
            continue
        if machine_filter and machine_filter not in {m.lower() for m in item["machines"]} | {m.lower() for m in item["machine_ids"]}:
            continue
        item["body"] = row.get("body_text")
        out.append(item)
    return out


def _resource_search_term(text: str) -> str:
    return re.sub(r"[\s_\-‐‑–]+", "", text.casefold())


async def model_page(session: AsyncSession, tenant_id: UUID, *, q: str = "", state: str = "",
                     machine: str = "", offset: int = 0, limit: int = 50) -> dict[str, Any]:
    """Page the local model catalog. Use its reference index for filtering, never read a model body."""
    if not 1 <= limit <= 200 or offset < 0:
        raise AppError(422, "INVALID_PAGE", "Invalid model page.")
    params = {"tenant": tenant_id}
    rows = await fetch_all(session, """
        SELECT g.id,g.display_name,g.description,g.state,g.version,g.sample_ms,g.created_at,g.updated_at,
               s.sampled_at,s.error_count
          FROM output_groups g LEFT JOIN model_state s ON s.group_id=g.id
         WHERE g.tenant_id=:tenant AND g.status<>'ARCHIVED'
         ORDER BY lower(g.display_name),g.id
    """, params)
    refs = await fetch_all(session, """
        SELECT r.model_id,r.ref_kind,r.ref_id FROM model_refs r JOIN output_groups g ON g.id=r.model_id
         WHERE r.tenant_id=:tenant AND g.tenant_id=:tenant AND g.status<>'ARCHIVED'
    """, params)
    machines = {}
    options: dict[str, dict[str, str]] = {}
    counts = {}
    if refs:
        catalog = await E.load_catalog(session,tenant_id,{row["ref_id"] for row in refs if row["ref_kind"]=="signal"})
        for row in refs:
            mid = row["model_id"]
            counts[mid] = counts.get(mid,0) + 1
            rid = str(row["ref_id"])
            if row["ref_kind"] == "signal":
                signal = catalog.signal(rid)
                if signal is None:
                    continue
                rid = signal.resource_id
            resource = catalog.nearest_of_type(rid,"machine") or catalog.resource(rid)
            if resource:
                machines.setdefault(mid,{})[resource.id] = resource.name
                options[resource.id] = {"id": resource.id, "name": resource.name, "code": resource.code}
    needle = q.strip().casefold()
    compact = _resource_search_term(needle)
    matching_resources = {
        rid for rid, option in options.items()
        if needle and any(
            needle in value.casefold() or (compact and compact in _resource_search_term(value))
            for value in (option["name"], option["code"])
        )
    }
    state = state.strip().upper()
    machine = machine.strip().casefold()
    try:
        machine_id = str(UUID(machine)) if machine else None
    except ValueError:
        machine_id = None
    matching = []
    for row in rows:
        labels = machines.get(row["id"],{})
        if state and row["state"] != state:
            continue
        # Current clients select a stable resource ID. Keep plain names for legacy clients.
        if machine:
            if machine_id is not None or machine in options:
                if (machine_id or machine) not in labels:
                    continue
            elif not any(machine == name.casefold() for name in labels.values()):
                continue
        if (needle and matching_resources.isdisjoint(labels)
                and not any(needle in s.casefold() for s in (row["display_name"],row["description"] or ""))):
            continue
        matching.append(row)
    offset = min(offset, ((len(matching)-1)//limit)*limit) if matching else 0
    page = matching[offset:offset+limit]
    # Leaf counts include non-indexed container/legacy spec forms; inspect only this page's specs.
    specs = await fetch_all(session,"SELECT id,spec_json FROM output_groups WHERE tenant_id=:tenant AND id=ANY(CAST(:ids AS uuid[]))",
                            {**params,"ids":[r["id"] for r in page]}) if page else []
    fields = {row["id"]:B.field_count(_spec_of(row)) for row in specs}
    items = []
    for row in page:
        mid = row["id"]
        labels = sorted(machines.get(mid,{}).items(),key=lambda kv:(kv[1].casefold(),kv[0]))
        items.append({"id":str(mid),"name":row["display_name"],"description":row["description"] or "",
                      "sample_ms":row["sample_ms"],"state":row["state"],"version":row["version"],
                      "field_count":fields.get(mid,0),"ref_count":counts.get(mid,0),
                      "machine_ids":[key for key,_ in labels],"machines":[name for _,name in labels],
                      "created_at":iso_ms(row["created_at"]),"updated_at":iso_ms(row["updated_at"]),
                      "last_sampled_at":iso_ms(row["sampled_at"]),"error_count":row["error_count"] or 0})
    return {"items":items,"offset":offset,"limit":limit,"total":len(rows),"matched":len(matching),
            "running":sum(r["state"]=="RUNNING" for r in matching),
            "machine_options": sorted(options.values(), key=lambda item: (item["name"].casefold(), item["id"])),
            "machines":sorted({name for owners in machines.values() for name in owners.values()},key=str.casefold)}


async def get_model(session: AsyncSession, tenant_id: UUID, model_id: UUID, *, catalog: R.Catalog | None = None) -> dict[str, Any]:
    row = await _model_row(session, tenant_id, model_id)
    stored = _spec_of(row)
    signals, _resources = B.spec_refs(stored)
    if catalog is None:
        catalog = await E.load_catalog(session, tenant_id, signals)
    state_row = await fetch_one(session, "SELECT body_text, sampled_at, errors_json, error_count FROM model_state WHERE group_id = :id", {"id": model_id})
    rendered, issues = B.render_spec(stored, catalog, await _signal_meta(session, signals))
    out = _summary(row, catalog, state_row)
    out["spec"] = rendered
    out["issues"] = issues
    out["latest"] = _latest_out(state_row)
    out["latest"]["fields"], out["latest"]["quality"] = await _quality_of(session, tenant_id, B.compile_spec(stored), catalog)
    return out


async def latest(session: AsyncSession, tenant_id: UUID, model_id: UUID) -> dict[str, Any]:
    """Latest body + per-field data quality (good / stale / paused / missing …) of its sources."""
    model = await _model_row(session, tenant_id, model_id)
    row = await fetch_one(session, "SELECT body_text, sampled_at, errors_json FROM model_state WHERE group_id = :id", {"id": model_id})
    out = _latest_out(row)
    compiled = B.compile_spec(_spec_of(model))
    catalog = await E.load_catalog(session, tenant_id, compiled.signal_ids)
    out["fields"], out["quality"] = await _quality_of(session, tenant_id, compiled, catalog)
    return out


async def snapshots(session: AsyncSession, tenant_id: UUID, model_id: UUID, *, limit: int = 20) -> list[dict[str, Any]]:
    await _model_row(session, tenant_id, model_id)
    bounded = min(max(int(limit), 1), SNAPSHOT_LIMIT)
    if isinstance(session, AsyncSession):
        from factorix.modules.history_repository import _active_epoch_for, get_model_snapshot_provider

        snap_provider = get_model_snapshot_provider()
        if snap_provider is not None:
            epoch = await _active_epoch_for(session, tenant_id)
            td_records = await snap_provider.list_snapshots(
                tenant_id,
                model_id,
                limit=bounded,
                active_epoch=epoch,
            )
            if td_records or epoch > 1:
                return [
                    {
                        "sampled_at": iso_ms(rec.sampled_at),
                        "body": rec.body,
                        "errors": rec.errors,
                        "error_count": rec.error_count,
                    }
                    for rec in td_records
                ]

    rows = await fetch_all(
        session,
        """
        SELECT sampled_at, body_text, errors_json, error_count FROM model_snapshots
        WHERE group_id = :id ORDER BY id DESC LIMIT :limit
        """,
        {"id": model_id, "limit": bounded},
    )
    out = []
    for row in rows:
        errors = E._json(row.get("errors_json"))
        out.append(
            {
                "sampled_at": iso_ms(row["sampled_at"]),
                "body": row["body_text"],
                "errors": errors if isinstance(errors, list) else [],
                "error_count": int(row.get("error_count") or 0),
            }
        )
    return out


# ============================================================================================
# Write
# ============================================================================================


async def _insert(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    name: str,
    description: str,
    sample_ms: int,
    state: str,
    stored: dict[str, Any],
) -> UUID:
    model_id = uuid4()
    now = utcnow()
    try:
        await execute(
            session,
            """
            INSERT INTO output_groups (
                id, tenant_id, resource_id, key, display_name, topic_template, projection_policy_json, version, status,
                kind, emit_policy_json, created_at, updated_at, spec_json, sample_ms, state, description
            ) VALUES (
                :id, :tenant_id, NULL, :key, :name, '', CAST('{}' AS jsonb), 1, 'ACTIVE',
                'STATE', CAST(:emit AS jsonb), :now, :now, CAST(:spec AS jsonb), :sample_ms, :state, :description
            )
            """,
            {
                "id": model_id,
                "tenant_id": tenant_id,
                "key": f"dm-{model_id.hex[:12]}",
                "name": name,
                "emit": jsonb(_DEFAULT_EMIT),
                "now": now,
                "spec": jsonb(stored),
                "sample_ms": sample_ms,
                "state": state,
                "description": description,
            },
        )
    except IntegrityError as exc:
        raise _duplicate_name() from exc
    await _write_refs(session, tenant_id, model_id, stored)
    return model_id


async def create_model(session: AsyncSession, tenant_id: UUID, actor: UUID, body: DataModelIn, correlation_id: str) -> dict[str, Any]:
    name = _name(body.name)
    sample_ms = _sample_ms(body.sample_ms)
    state = _state(body.state)
    description = _description(body.description)
    catalog = await E.load_catalog(session, tenant_id)
    stored, issues = B.resolve_spec(body.spec, catalog)
    issues.extend(await _strict_issues(session, tenant_id, stored))
    if B.has_errors(issues):
        raise _spec_error(issues)
    if await _name_taken(session, tenant_id, name):
        raise _duplicate_name()
    model_id = await _insert(session, tenant_id, name=name, description=description, sample_ms=sample_ms, state=state, stored=stored)
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="DATA_MODEL_CREATED",
        actor_id=actor,
        entity_type="data_model",
        entity_id=model_id,
        before=None,
        after={"name": name, "sample_ms": sample_ms, "state": state, "fields": B.field_count(stored)},
        correlation_id=correlation_id,
    )
    _changed(session, tenant_id, model_id)
    await _emit_model_catalog(session, tenant_id, model_id, name=name, state=state, version=1, stored=stored)
    return await get_model(session, tenant_id, model_id, catalog=catalog)


async def _emit_model_catalog(
    session: AsyncSession,
    tenant_id: UUID,
    model_id: UUID,
    *,
    name: str,
    state: str,
    version: int,
    stored: dict[str, Any],
) -> None:
    """Mirror a Data Model mutation into the edge catalog journal (EDGE-029)."""
    from factorix.application.replication.catalog_export import emit_catalog_change_safely
    from factorix.modules import storage_bindings as SB

    fields = [
        {"path": leaf["path"], "data_type": leaf.get("data_type") or "float64", "unit": leaf.get("unit")}
        for leaf in SB.model_leaf_fields(stored)
    ]
    await emit_catalog_change_safely(
        session,
        tenant_id=tenant_id,
        entity_kind="model",
        entity_id=model_id,
        payload={
            "name": name,
            "status": str(state or "RUNNING"),
            "schema_version": int(stored.get("schema_version") or 1),
            "fields": fields,
            "safe_spec": {"output_policy": stored.get("output_policy") or "LATEST"},
            "revision": int(version),
        },
    )


def _version_conflict(current: int) -> AppError:
    return AppError(
        409,
        "VERSION_CONFLICT",
        "This model was changed by someone else. Reload it and try again.",
        extra={"current_version": current},
    )


async def patch_model(session: AsyncSession, tenant_id: UUID, actor: UUID, model_id: UUID, body: DataModelPatch, correlation_id: str,
                      *, permissions: frozenset[str] = frozenset()) -> dict[str, Any]:
    current = await _model_row(session, tenant_id, model_id, lock=True)
    if int(current["version"]) != body.version:
        raise _version_conflict(int(current["version"]))
    if body.resume_on_save:
        from factorix.platform.permissions import MODELS_OPERATE
        if MODELS_OPERATE not in permissions:
            raise AppError(403, "FORBIDDEN", "You need model operation permission to resume this model.")
    next_state = "RUNNING" if body.resume_on_save else str(current.get("state") or "RUNNING")
    name = _name(body.name) if body.name is not None else current["display_name"]
    if name.lower() != str(current["display_name"]).lower() and await _name_taken(session, tenant_id, name, exclude=model_id):
        raise _duplicate_name()
    sample_ms = _sample_ms(body.sample_ms) if body.sample_ms is not None else int(current["sample_ms"])
    description = _description(body.description) if body.description is not None else (current.get("description") or "")
    stored = _spec_of(current)
    catalog: R.Catalog | None = None
    if body.spec is not None:
        catalog = await E.load_catalog(session, tenant_id)
        stored, issues = B.resolve_spec(body.spec, catalog, B.refresh_labels(stored.get("labels") or {}, catalog))
        issues.extend(await _strict_issues(session, tenant_id, stored))
        if B.has_errors(issues):
            raise _spec_error(issues)
        if stored != _spec_of(current):
            from factorix.modules.data_model_impact import require_compatible_consumers
            await require_compatible_consumers(session, tenant_id, model_id, stored, permissions)
    try:
        updated = await execute_rowcount(
            session,
            """
            UPDATE output_groups
            SET display_name = :name, description = :description, sample_ms = :sample_ms, state = :state, spec_json = CAST(:spec AS jsonb),
                version = version + 1, updated_at = :now
            WHERE id = :id AND tenant_id = :tenant_id AND version = :version AND status <> 'ARCHIVED'
            """,
            {
                "name": name,
                "description": description,
                "sample_ms": sample_ms,
                "state": next_state,
                "spec": jsonb(stored),
                "now": utcnow(),
                "id": model_id,
                "tenant_id": tenant_id,
                "version": body.version,
            },
        )
    except IntegrityError as exc:
        raise _duplicate_name() from exc
    if updated != 1:
        raise _version_conflict(int(current["version"]))
    if body.spec is not None:
        await _write_refs(session, tenant_id, model_id, stored)
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="DATA_MODEL_UPDATED",
        actor_id=actor,
        entity_type="data_model",
        entity_id=model_id,
        before={"version": int(current["version"]), "name": current["display_name"], "sample_ms": int(current["sample_ms"])},
        after={"version": int(current["version"]) + 1, "name": name, "sample_ms": sample_ms, "spec_changed": body.spec is not None},
        correlation_id=correlation_id,
    )
    if current.get("state") == "PAUSED" and next_state == "RUNNING":
        await audit(
            session, tenant_id=tenant_id, actor_id=actor, event_type="DATA_MODEL_RESUMED",
            entity_type="data_model", entity_id=model_id, correlation_id=correlation_id,
            before={"state": "PAUSED", "version": body.version},
            after={"state": "RUNNING", "version": body.version + 1},
        )
    _changed(session, tenant_id, model_id)
    await _emit_model_catalog(
        session, tenant_id, model_id, name=name,
        state=next_state, version=int(current["version"]) + 1, stored=stored,
    )
    return await get_model(session, tenant_id, model_id, catalog=catalog)


async def _archive(session: AsyncSession, tenant_id: UUID, actor: UUID | None, row: dict[str, Any], correlation_id: str, *, reason: str | None = None) -> None:
    await execute(
        session,
        "UPDATE output_groups SET status = 'ARCHIVED', archived_at = COALESCE(archived_at, :now), version = version + 1, updated_at = :now WHERE id = :id AND tenant_id = :tenant_id",
        {"now": utcnow(), "id": row["id"], "tenant_id": tenant_id},
    )
    await execute(session, "DELETE FROM model_state WHERE group_id = :id", {"id": row["id"]})
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="DATA_MODEL_DELETED",
        actor_id=actor,
        entity_type="data_model",
        entity_id=as_uuid(row["id"]),
        before={"name": row["display_name"], "state": row.get("state"), "version": int(row["version"])},
        after={"status": "ARCHIVED", **({"reason": reason} if reason else {})},
        correlation_id=correlation_id,
    )
    _changed(session, tenant_id, as_uuid(row["id"]))
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    await emit_catalog_change_safely(
        session, tenant_id=tenant_id, entity_kind="model", entity_id=as_uuid(row["id"]),
        operation="TOMBSTONE", payload={"status": "ARCHIVED"},
    )


async def _model_reference_blockers(session: AsyncSession, tenant_id: UUID, model_id: UUID) -> list[str]:
    params = {"tenant_id": tenant_id, "id": model_id, "needle": f"%{model_id}%"}
    checks = (
        ("Recording bindings", "SELECT 1 FROM storage_bindings WHERE tenant_id=:tenant_id AND model_id=:id"),
        ("Storage field bindings", "SELECT 1 FROM storage_field_bindings WHERE tenant_id=:tenant_id AND model_id=:id"),
        ("Storage dependencies", "SELECT 1 FROM storage_dependencies WHERE tenant_id=:tenant_id AND target_id=:id"),
        ("Dashboard references", "SELECT 1 FROM dashboards WHERE tenant_id=:tenant_id AND draft_json::text ILIKE :needle"),
        ("Published dashboard references", "SELECT 1 FROM dashboard_revisions r JOIN dashboards d ON d.id=r.dashboard_id WHERE d.tenant_id=:tenant_id AND COALESCE(r.document_json::text,r.widget_configs_json::text) ILIKE :needle"),
        ("Template references", "SELECT 1 FROM dashboard_templates WHERE tenant_id=:tenant_id AND document_json::text ILIKE :needle"),
        ("Storage drafts", "SELECT 1 FROM storage_object_drafts WHERE tenant_id=:tenant_id AND spec_json::text ILIKE :needle"),
        ("Pending capture", "SELECT 1 FROM replication_capture_intents WHERE tenant_id=:tenant_id AND source_id=:id AND source_kind='model' AND state='PENDING'"),
        ("Pending replication", "SELECT 1 FROM replication_outbox WHERE tenant_id=:tenant_id AND source_id=:id AND source_kind='model' AND state IN ('PREPARED','READY','IN_FLIGHT','RECEIPTED','REPAIR','GAP')"),
    )
    return [label for label, sql in checks if await fetch_one(session, sql + " LIMIT 1", params)]


async def _model_delete_blockers(session: AsyncSession, tenant_id: UUID, model_id: UUID) -> list[str]:
    params = {"tenant_id": tenant_id, "id": model_id}
    checks = (
        ("Retained snapshots", "SELECT 1 FROM model_snapshots WHERE tenant_id=:tenant_id AND group_id=:id"),
        ("Output deliveries", "SELECT 1 FROM output_deliveries WHERE tenant_id=:tenant_id AND group_id=:id"),
    )
    blockers = [label for label, sql in checks if await fetch_one(session, sql + " LIMIT 1", params)]
    return blockers + await _model_reference_blockers(session, tenant_id, model_id)


async def archive_model(session: AsyncSession, tenant_id: UUID, actor: UUID, model_id: UUID,
                        body: ArchiveIn, correlation_id: str) -> dict[str, Any]:
    current = await _model_row(session, tenant_id, model_id, lock=True)
    if int(current["version"]) != body.version:
        raise _version_conflict(int(current["version"]))
    if current["status"] != "ACTIVE" or current["state"] != "PAUSED":
        raise AppError(409, "MODEL_NOT_PAUSED", "Pause the model before archiving it.")

    blockers = await _model_reference_blockers(session, tenant_id, model_id)
    # Field consumers can reference a point rather than its model. Keep retired identities
    # in scope as well, since a saved route or rule may still name an earlier generation.
    consumers = await fetch_all(session, """
        WITH fields AS (
            SELECT point_id FROM integration_model_fields
            WHERE tenant_id=:tenant AND model_id=:model AND NOT replica
        )
        SELECT 'Unfinished output deliveries' AS label WHERE EXISTS (
            SELECT FROM output_deliveries WHERE tenant_id=:tenant AND group_id=:model AND status<>'SENT'
        )
        UNION ALL SELECT 'Field publications' WHERE EXISTS (
            SELECT FROM integration_model_publications WHERE tenant_id=:tenant AND model_id=:model
        )
        UNION ALL SELECT 'External exports' WHERE EXISTS (
            SELECT FROM edge_external_export_grants WHERE tenant_id=:tenant AND source_kind='model_field'
                AND source_id IN (SELECT point_id FROM fields)
        )
        UNION ALL SELECT 'Model result consents' WHERE EXISTS (
            SELECT FROM edge_model_result_consents WHERE tenant_id=:tenant AND model_id=:model
        )
        UNION ALL SELECT 'Integration outputs' WHERE EXISTS (
            SELECT FROM integration_outputs o WHERE o.tenant_id=:tenant AND o.state<>'REVOKED'
                AND o.point_ids && ARRAY(SELECT point_id FROM fields)
        )
        UNION ALL SELECT 'Pending integration deliveries' WHERE EXISTS (
            SELECT FROM integration_deliveries d JOIN integration_outputs o
                ON o.tenant_id=d.tenant_id AND o.id=d.output_id
            WHERE d.tenant_id=:tenant AND d.status IN ('PENDING','SENDING')
                AND o.point_ids && ARRAY(SELECT point_id FROM fields)
        )
        UNION ALL SELECT 'Application grants' WHERE EXISTS (
            SELECT FROM integration_applications a JOIN installation_profile i
                ON i.singleton_id=1 AND i.installation_id=a.installation_id
            CROSS JOIN LATERAL jsonb_array_elements(a.scope_json->'grants') g
            WHERE a.tenant_id=:tenant AND a.enabled AND g->>'origin_id'=i.installation_id::text
                AND g->>'source_kind' IN ('model','model_field') AND g->>'source_id'=CAST(:model AS text)
        )
        UNION ALL SELECT 'Alarm rules' WHERE EXISTS (
            SELECT FROM alarm_rules WHERE tenant_id=:tenant AND source_kind='model_field'
                AND source_id IN (SELECT point_id FROM fields)
        )
        UNION ALL SELECT 'Report templates' WHERE EXISTS (
            SELECT FROM report_templates t WHERE t.tenant_id=:tenant AND (
                t.spec::text ILIKE :needle OR EXISTS (
                    SELECT FROM fields WHERE strpos(lower(CAST(t.spec AS text)), CAST(point_id AS text)) > 0
                )
            )
        )
        UNION ALL SELECT 'Saved historian views' WHERE EXISTS (
            SELECT FROM saved_queries WHERE tenant_id=:tenant AND query_spec_json::text ILIKE :needle
        )
        UNION ALL SELECT 'Replication backfills' WHERE EXISTS (
            SELECT FROM replication_backfill_jobs WHERE tenant_id=:tenant
                AND status IN ('QUEUED','RUNNING','PAUSED') AND selector_json::text ILIKE :needle
        )
    """, {"tenant": tenant_id, "model": model_id, "needle": f"%{model_id}%"})
    blockers.extend(row["label"] for row in consumers)
    if blockers:
        raise AppError(409, "ARCHIVE_BLOCKED", "Resolve model dependencies before archiving: " + ", ".join(blockers))
    await _archive(session, tenant_id, actor, current, correlation_id)
    return {"id": str(model_id), "status": "ARCHIVED"}


async def delete_model(session: AsyncSession, tenant_id: UUID, actor: UUID, model_id: UUID, correlation_id: str, *, version: int | None = None) -> dict[str, Any]:
    current = await _model_row(session, tenant_id, model_id, lock=True)
    if version is None or int(current["version"]) != version:
        raise _version_conflict(int(current["version"]))
    blockers = await _model_delete_blockers(session,tenant_id,model_id)
    if blockers:
        raise AppError(409,"DELETE_BLOCKED","Model has retained dependencies: "+", ".join(blockers))
    # TDengine history is not deleted. Only explicitly owned control-plane definitions/state are removed.
    params = {"tenant_id":tenant_id,"id":model_id,"version":version}
    await execute(session,"DELETE FROM model_state WHERE tenant_id=:tenant_id AND group_id=:id",params)
    await execute(session,"DELETE FROM model_refs WHERE tenant_id=:tenant_id AND model_id=:id",params)
    deleted = await execute_rowcount(session,"DELETE FROM output_groups WHERE tenant_id=:tenant_id AND id=:id AND version=:version",params)
    if deleted != 1:
        raise _version_conflict(int(current["version"]))
    from factorix.application.replication.catalog_export import record_catalog_change
    await record_catalog_change(session,tenant_id=tenant_id,entity_kind="model",entity_id=model_id,operation="TOMBSTONE",payload={"status":"DELETED"})
    await audit(session,tenant_id=tenant_id,event_type="DATA_MODEL_DELETED",actor_id=actor,entity_type="data_model",entity_id=model_id,before={"name":current["display_name"],"version":version},after={"status":"DELETED"},correlation_id=correlation_id)
    _changed(session, tenant_id, model_id)
    return {"id": str(model_id), "deleted": True}


async def set_state(session: AsyncSession, tenant_id: UUID, actor: UUID, model_id: UUID, state: str, body: StateChangeIn | None, correlation_id: str) -> dict[str, Any]:
    current = await _model_row(session, tenant_id, model_id, lock=True)
    if body is not None and body.version is not None and int(current["version"]) != body.version:
        raise _version_conflict(int(current["version"]))
    if current["state"] != state:
        await execute(
            session,
            "UPDATE output_groups SET state = :state, version = version + 1, updated_at = :now WHERE id = :id AND tenant_id = :tenant_id",
            {"state": state, "now": utcnow(), "id": model_id, "tenant_id": tenant_id},
        )
        await audit(
            session,
            tenant_id=tenant_id,
            event_type="DATA_MODEL_PAUSED" if state == "PAUSED" else "DATA_MODEL_RESUMED",
            actor_id=actor,
            entity_type="data_model",
            entity_id=model_id,
            before={"state": current["state"], "version": int(current["version"])},
            after={"state": state, "version": int(current["version"]) + 1},
            correlation_id=correlation_id,
        )
        _changed(session, tenant_id, model_id)
        await _emit_model_catalog(
            session, tenant_id, model_id, name=str(current["display_name"]), state=state,
            version=int(current["version"]) + 1, stored=_spec_of(current),
        )
    return await get_model(session, tenant_id, model_id)


# ============================================================================================
# Validate / preview
# ============================================================================================


async def _labels_of(session: AsyncSession, tenant_id: UUID, model_id: str | None, catalog: R.Catalog) -> dict[str, str]:
    if not model_id:
        return {}
    row = await fetch_one(
        session,
        "SELECT spec_json FROM output_groups WHERE id = :id AND tenant_id = :tenant_id",
        {"id": parse_uuid(model_id), "tenant_id": tenant_id},
    )
    # Refreshed like the rendered spec, so a typed $⚠missing[<current label>] maps back (R4-DM-12).
    return B.refresh_labels(_spec_of(row).get("labels") or {}, catalog) if row else {}


async def validate(session: AsyncSession, tenant_id: UUID, body: SpecIn) -> dict[str, Any]:
    catalog = await E.load_catalog(session, tenant_id)
    stored, issues = B.resolve_spec(body.spec, catalog, await _labels_of(session, tenant_id, body.model_id, catalog))
    issues.extend(await _strict_issues(session, tenant_id, stored))
    signals, _resources = B.spec_refs(stored)
    rendered, _missing = B.render_spec(stored, catalog, await _signal_meta(session, signals))
    machines, machine_ids, ref_count = involved(stored, catalog)
    return {
        "valid": not B.has_errors(issues),
        "errors": issues,
        "spec": rendered,
        "field_count": B.field_count(stored),
        "ref_count": ref_count,
        "machines": machines,
        "machine_ids": machine_ids,
    }


_preview_states: OrderedDict[tuple[str, str], tuple[float, dict[Any, Any]]] = OrderedDict()


def _preview_state(tenant_id: UUID, session_id: str | None) -> R.FilterState:
    if not session_id:
        return R.FilterState()
    now = time.monotonic()
    for key in [k for k, (used, _s) in _preview_states.items() if now - used > PREVIEW_TTL_S]:
        _preview_states.pop(key, None)
    key = (str(tenant_id), session_id)
    _used, base = _preview_states.get(key, (now, {}))
    _preview_states[key] = (now, base)
    _preview_states.move_to_end(key)
    while len(_preview_states) > PREVIEW_SESSIONS:
        _preview_states.popitem(last=False)
    return R.FilterState(base)


async def preview(session: AsyncSession, tenant_id: UUID, body: SpecIn) -> dict[str, Any]:
    """Evaluate an unsaved spec once against current data (the editor's live preview)."""
    now = utcnow()
    catalog = await E.load_catalog(session, tenant_id)
    stored, issues = B.resolve_spec(body.spec, catalog, await _labels_of(session, tenant_id, body.model_id, catalog))
    issues.extend(await _strict_issues(session, tenant_id, stored))
    if any(item["code"] == "INVALID_SPEC" for item in issues):
        return {"body": None, "sampled_at": iso_ms(now), "errors": issues, "fields": [], "quality": None}
    compiled = B.compile_spec(stored)
    blocking: dict[str, dict[str, Any]] = {}
    for item in issues:
        if item.get("severity", "error") == "error":
            blocking.setdefault(item["path"], item)
    if compiled.strict is not None:
        readings = await E.load_strict_readings(session, tenant_id, compiled.signal_ids, now=now)
        result = E.evaluate_strict_model(compiled, readings, now)
        errors = [item for item in issues if item.get("severity", "error") == "error"]
        errors.extend(err for err in result.errors if err["path"] not in blocking)
        err_by_path = {item["path"]: item["message"] for item in result.errors}
        fields = []
        for row in result.fields:
            if row["path"] in blocking:
                row = {**row, "value": None, "error": blocking[row["path"]]["message"]}
            err = row.get("error") or err_by_path.get(row["path"])
            fields.append({**row, "quality": "bad" if err else "good", "quality_reason": err})
        quality = {
            "status": "bad" if errors else "good",
            "counts": {"bad": sum(1 for f in fields if f["quality"] == "bad")} if errors else {"good": len(fields)},
            "affected_fields": sum(1 for f in fields if f["quality"] != "good"),
            "paused_sources": [],
            "stale_sources": [],
        }
        return {"body": result.text, "sampled_at": iso_ms(now), "errors": errors, "fields": fields, "quality": quality}
    result = await E.evaluate_once(session, tenant_id, compiled, catalog, now, _preview_state(tenant_id, body.session_id))
    errors = [item for item in issues if item.get("severity", "error") == "error"]
    errors.extend(err for err in result.errors if err["path"] not in blocking)
    quality_rows, quality = await _quality_of(session, tenant_id, compiled, catalog)
    fields = []
    for row, q in zip(result.fields, quality_rows):
        if row["path"] in blocking:
            row = {**row, "value": None, "error": blocking[row["path"]]["message"]}
        fields.append({**row, "quality": q["quality"], "quality_reason": q.get("reason")})
    return {"body": result.text, "sampled_at": iso_ms(now), "errors": errors, "fields": fields, "quality": quality}


def functions() -> dict[str, Any]:
    return {"functions": R.function_catalog(), "examples": R.EXAMPLES}


# ============================================================================================
# Duplicate (with retargeting)
# ============================================================================================


def copy_name(name: str, source_name: str | None, target_name: str | None) -> str:
    if target_name is None:
        return f"{name} (copy)"
    if source_name and source_name in name:
        return name.replace(source_name, target_name)
    return f"{name} - {target_name}"


async def _free_name(session: AsyncSession, tenant_id: UUID, base: str, reserved: set[str]) -> str:
    name, n = base[:MAX_NAME_LEN], 2
    while name.lower() in reserved or await _name_taken(session, tenant_id, name):
        name = f"{base[: MAX_NAME_LEN - 6]} ({n})"
        n += 1
    reserved.add(name.lower())
    return name


async def duplicate(session: AsyncSession, tenant_id: UUID, actor: UUID, model_id: UUID, body: DuplicateIn, correlation_id: str) -> dict[str, Any]:
    source = await _model_row(session, tenant_id, model_id, lock=not body.dry_run)
    if body.source_version is not None and int(source["version"]) != body.source_version:
        raise _version_conflict(int(source["version"]))
    catalog = await E.load_catalog(session, tenant_id)
    stored = _spec_of(source)
    extra = [(str(parse_uuid(p.from_resource_id)), str(parse_uuid(p.to_resource_id))) for p in body.retarget]
    for _from, to in extra:
        if not catalog.resource_live(to):
            raise AppError(422, "INVALID_TARGET", "A retarget resource does not exist or is archived.")
    targets = list(dict.fromkeys(str(parse_uuid(t)) for t in body.targets))
    if body.expected_plans is not None and (not targets or set(body.expected_plans) != set(targets)):
        raise AppError(409, "COPY_PLAN_CHANGED", "Check all selected targets again before copying.")
    if len(targets) > MAX_TARGETS:
        raise AppError(422, "LIMIT", f"Duplicate to at most {MAX_TARGETS} resources at once.")
    state = _state(body.state, default=source.get("state") or "RUNNING")
    plans: list[tuple[str | None, list[tuple[str, str]], str | None]] = []  # (target id, pairs, explicit name)
    source_name: str | None = None
    if targets:
        if body.source_resource_id:
            source_resource = str(parse_uuid(body.source_resource_id))
        else:
            _machines, machine_ids, _n = involved(stored, catalog)
            if len(machine_ids) != 1:
                raise AppError(
                    422,
                    "SOURCE_REQUIRED",
                    "This model uses several machines; choose which one each target replaces.",
                    field_errors=[{"path": "source_resource_id", "code": "REQUIRED"}],
                )
            source_resource = machine_ids[0]
        src = catalog.resource(source_resource)
        source_name = src.name if src else None
        for target in targets:
            if not catalog.resource_live(target):
                raise AppError(422, "INVALID_TARGET", "A target resource does not exist or is archived.")
            plans.append((target, [(source_resource, target), *extra], None))
    else:
        plans.append((None, extra, body.name.strip() if body.name and body.name.strip() else None))
    reserved: set[str] = set()
    created: list[dict[str, Any]] = []
    # Resolve all targets before creating any copy. A single stale confirmation
    # must not allow an earlier target through, even in a multi-target request.
    prepared = []
    for target, pairs, explicit in plans:
        validate_pairs(stored, catalog, pairs)
        mapping, unmatched, replaced = retarget_plan(stored, catalog, pairs)
        skipped = bool(body.skip_unmatched and target is not None and unmatched)
        copy_spec = B.retarget_spec(stored, mapping)
        copy_spec, issues = B.resolve_spec(copy_spec, catalog, stored.get("labels") or {})
        if not skipped:
            issues.extend(await _strict_issues(session, tenant_id, copy_spec))
            if B.has_errors(issues):
                raise _spec_error(issues)
        target_info = catalog.resource(target) if target else None
        confirmed = (body.expected_plans or {}).get(target) if target else None
        if confirmed:
            explicit = confirmed.name
        if explicit is not None:
            name = _name(explicit)
            if name.lower() in reserved or await _name_taken(session, tenant_id, name):
                raise _duplicate_name()
            reserved.add(name.lower())
        else:
            name = await _free_name(session, tenant_id, copy_name(source["display_name"], source_name, target_info.name if target_info else None), reserved)
        fingerprint = plan_digest(source=str(model_id), version=int(source["version"]), name=name, pairs=pairs,
                                  catalog=catalog, mapping=mapping, unmatched=unmatched)
        if confirmed and confirmed.fingerprint != fingerprint:
            raise AppError(409, "COPY_PLAN_CHANGED", "Source or target signals changed. Review the target mappings again.")
        if skipped:
            reserved.discard(name.lower())
        # Never start a partial copy against the old machine automatically.
        copy_state = "PAUSED" if unmatched else state
        prepared.append((target, name, copy_spec, unmatched, replaced, skipped, fingerprint, copy_state))
    for target, name, copy_spec, unmatched, replaced, skipped, fingerprint, copy_state in prepared:
        new_id: UUID | None = None
        if not body.dry_run and not skipped:
            new_id = await _insert(
                session,
                tenant_id,
                name=name,
                description=source.get("description") or "",
                sample_ms=int(source["sample_ms"]),
                state=copy_state,
                stored=copy_spec,
            )
            await audit(
                session,
                tenant_id=tenant_id,
                event_type="DATA_MODEL_DUPLICATED",
                actor_id=actor,
                entity_type="data_model",
                entity_id=new_id,
                before={"source_id": str(model_id), "name": source["display_name"]},
                after={"name": name, "target_resource_id": target, "replaced": replaced, "unmatched": len(unmatched),
                       "state": copy_state, "source_version": int(source["version"])},
                correlation_id=correlation_id,
            )
            _changed(session, tenant_id, new_id)
            await _emit_model_catalog(session, tenant_id, new_id, name=name, state=copy_state, version=1, stored=copy_spec)
        created.append(
            {
                "id": str(new_id) if new_id else None,
                "name": name,
                "target_resource_id": target,
                "plan_fingerprint": fingerprint,
                "state": copy_state,
                "replaced": replaced,
                "unmatched": unmatched,
                "unmatched_fields": sum(int(u.get("count") or 1) for u in unmatched),
                "skipped": skipped,
            }
        )
    return {"created": created}


# ============================================================================================
# Catalog (signal picker tree)
# ============================================================================================


async def catalog_tree(session: AsyncSession, tenant_id: UUID, *, resource_id: str | None = None, q: str | None = None) -> dict[str, Any]:
    catalog = await E.load_catalog(session, tenant_id)
    type_rows = await fetch_all(session, "SELECT key, name FROM resource_types WHERE tenant_id = :tenant_id ORDER BY key", {"tenant_id": tenant_id})
    type_names = {str(r["key"]): str(r["name"]) for r in type_rows}
    active = [r for r in catalog.resources.values() if r.active]
    if resource_id:
        root = str(parse_uuid(resource_id))
        if not catalog.resource_live(root):
            raise AppError(404, "NOT_FOUND", "Resource not found.")
        scope = {root} | {r.id for r in catalog.descendants(root) if r.active}
    else:
        scope = {r.id for r in active}
    needle = _resource_search_term(q or "")
    signals_by_res: dict[str, list[R.SignalInfo]] = {}
    matching_resources = {
        r.id for r in active if needle and any(needle in _resource_search_term(v) for v in (r.id, r.name, r.code))
    }
    for rid in scope:
        sigs = catalog.signals_of(rid)
        if needle and rid not in matching_resources and not any(a.id in matching_resources for a in catalog.ancestors(rid)):
            sigs = [s for s in sigs if any(needle in _resource_search_term(v) for v in (s.id, s.key, s.name))]
        if sigs:
            signals_by_res[rid] = sorted(sigs, key=lambda s: s.key)
    include = set(signals_by_res)
    if not needle:
        include |= scope
    for rid in list(include):
        include |= {a.id for a in catalog.ancestors(rid)}
    all_signal_ids = [s.id for sigs in signals_by_res.values() for s in sigs]
    samples, qualities = await E.load_samples(session, tenant_id, all_signal_ids)
    meta = await _signal_meta(session, all_signal_ids)
    latest_rows = await fetch_all(
        session,
        "SELECT signal_id, source_time, received_time FROM latest_signal_state WHERE tenant_id = :tenant_id AND signal_id = ANY(:ids)",
        {"tenant_id": tenant_id, "ids": E._uuids(all_signal_ids)},
    ) if all_signal_ids else []
    times = {str(r["signal_id"]).lower(): r for r in latest_rows}
    resources_out = []
    ordered = [r for r in (catalog.resource(rid) for rid in include) if r is not None and r.active]
    for res in sorted(ordered, key=lambda r: (len(catalog.ancestors(r.id)), r.name.lower(), r.id)):
        sigs = signals_by_res.get(res.id, []) if res.id in scope else []
        signal_rows = []
        for sig in sigs:
            sample = samples.get(sig.id)
            info = meta.get(sig.id, {})
            t = times.get(sig.id, {})
            signal_rows.append(
                {
                    "id": sig.id,
                    "key": sig.key,
                    "name": sig.name,
                    "data_type": "boolean" if sig.data_type == "bool" else sig.data_type,
                    "unit": sig.unit,
                    "ref": catalog.signal_text(sig.id),
                    "value": None if sample is None else sample.value,
                    "quality": qualities.get(sig.id),
                    "source_time": iso_ms(t.get("source_time")) if t else (iso_ms(sample.source_time) if sample else None),
                    "received_time": iso_ms(t.get("received_time")) if t else (iso_ms(sample.received_time) if sample else None),
                    "protocol": info.get("protocol"),
                    "connection_id": info.get("connection_id"),
                    "connection_name": info.get("connection_name"),
                }
            )
        resources_out.append(
            {
                "id": res.id,
                "parent_id": res.parent_id,
                "type_key": res.type_key,
                "type_name": type_names.get(res.type_key, res.type_key),
                "name": res.name,
                "code": res.code,
                "path": catalog.path_names(res.id),
                "ref": catalog.resource_path_text(res.id),
                "signal_count": len(catalog.signals_of(res.id)),
                "signals": signal_rows,
            }
        )
    return {"types": [{"key": k, "name": v} for k, v in type_names.items()], "resources": resources_out}


# ============================================================================================
# Usage (impact of disabling/deleting signals and archiving resources)
# ============================================================================================


def _usage_out(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": str(r["id"]), "name": r["display_name"], "display_name": r["display_name"], "status": r["state"], "state": r["state"]}
        for r in rows
    ]


async def models_using_signals(session: AsyncSession, tenant_id: UUID, signal_ids: Iterable[Any]) -> list[dict[str, Any]]:
    ids = E._uuids(signal_ids)
    if not ids:
        return []
    rows = await fetch_all(
        session,
        """
        SELECT DISTINCT g.id, g.display_name, g.state
        FROM model_refs r JOIN output_groups g ON g.id = r.model_id
        WHERE r.tenant_id = :tenant_id AND r.ref_kind = 'signal' AND r.ref_id = ANY(:ids) AND g.status = 'ACTIVE'
        ORDER BY g.display_name, g.id
        """,
        {"tenant_id": tenant_id, "ids": ids},
    )
    return _usage_out(rows)


async def models_using_resource(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> list[dict[str, Any]]:
    """Models referencing the resource, a descendant, or a signal of either."""
    rows = await fetch_all(
        session,
        """
        WITH RECURSIVE tree (id, depth) AS (
            SELECT CAST(:resource_id AS uuid), 0
            UNION ALL
            SELECT r.id, tree.depth + 1 FROM resources r JOIN tree ON r.parent_id = tree.id
            WHERE r.tenant_id = :tenant_id AND tree.depth < 32
        ),
        targets AS (
            SELECT 'resource' AS kind, id FROM tree
            UNION ALL
            SELECT 'signal', s.id FROM signal_definitions s JOIN tree ON s.resource_id = tree.id
        )
        SELECT DISTINCT g.id, g.display_name, g.state
        FROM targets t
        JOIN model_refs r ON r.tenant_id = :tenant_id AND r.ref_kind = t.kind AND r.ref_id = t.id
        JOIN output_groups g ON g.id = r.model_id AND g.status = 'ACTIVE'
        ORDER BY g.display_name, g.id
        """,
        {"tenant_id": tenant_id, "resource_id": resource_id},
    )
    return _usage_out(rows)


async def archive_models(session: AsyncSession, tenant_id: UUID, actor: UUID | None, models: list[dict[str, Any]], correlation_id: str, *, reason: str | None = None) -> list[dict[str, Any]]:
    """Archive the given models as part of a parent resource or signal change."""
    out: list[dict[str, Any]] = []
    for model in sorted(models, key=lambda m: str(m["id"])):
        row = await fetch_one(
            session,
            "SELECT id, display_name, state, version FROM output_groups WHERE id = :id AND tenant_id = :tenant_id AND status <> 'ARCHIVED' FOR UPDATE",
            {"id": as_uuid(model["id"]), "tenant_id": tenant_id},
        )
        if row is None:
            continue
        await _archive(session, tenant_id, actor, row, correlation_id, reason=reason)
        out.append({"id": str(row["id"]), "name": row["display_name"], "display_name": row["display_name"], "status": "ARCHIVED", "state": row["state"]})
    return out

