"""Managed recording for actually committed WSS Live samples.

Called by :func:`factorix.application.replication.live_apply.persist_live_latest`
inside the same PostgreSQL transaction that upserts ``replica_latest``. Nothing is
written to TDengine here: direct Signal rows and Data Model rows share the durable
``storage_record_outbox`` (with ``storage_field_state``) so receipt/ACK and later
recording commit or roll back together.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication.catalog_export import canonical_json
from factorix.domain.canonical import VALID_VALUE_TYPES, CanonicalObservation, normalize_value_type
from factorix.domain.quality import Origin, Quality
from factorix.modules import storage_model_recorder as SMR
from factorix.modules.common import execute, fetch_all
from factorix.modules.recording_policy import (
    DefaultRecordingPolicyEvaluator,
    ManagedBindingTarget,
    ManagedSeriesState,
    ManagedSubtableWrite,
    build_managed_target_from_storage_binding,
)
from factorix_core.contracts.replication_live import LiveSample
from factorix_core.tdengine.sql import parse_aware_ts

log = logging.getLogger(__name__)

_STATE_ENVELOPE_PREFIX = "live.v1:"
_MISSING = object()

# Bindings that feed a managed subtable, with the same active-object metadata used by the
# ingestion catalog. Mirrored Edge signals have no local signal_definitions row; their type and
# resource come from replica_signals (falling back to the binding's recorded source_data_type).
_SIGNAL_BINDINGS_SQL = """
    SELECT sb.id AS binding_id,
           sb.tenant_id,
           sb.physical_db,
           sb.physical_subtable,
           sb.target_column,
           rs.center_id AS signal_id,
           sb.model_id,
           sb.model_field_path,
           sb.row_assembly_policy,
           sb.policy_config_json,
           sb.binding_revision,
           sb.status AS binding_status,
           sb.canonical_source_id,
           so.status AS subtable_status,
           pso.status AS stable_status,
           COALESCE(so.parent_name, pr.td_stable, '') AS td_stable,
           rs.data_type AS data_type,
           rs.mapped_resource_id AS resource_id,
           so.tags_json AS subtable_tags_json,
           pso.tags_json AS stable_tags_json,
           pso.schema_json AS stable_columns_json
    FROM storage_bindings sb
    LEFT JOIN storage_objects so
      ON so.tenant_id = sb.tenant_id
     AND so.object_type = 'subtable'
     AND so.physical_db = sb.physical_db
     AND so.physical_name = sb.physical_subtable
    LEFT JOIN storage_objects pso
      ON pso.tenant_id = sb.tenant_id
     AND pso.object_type = 'stable'
     AND pso.physical_db = sb.physical_db
     AND pso.physical_name = so.parent_name
    LEFT JOIN storage_physical_registry pr
      ON pr.tenant_id = sb.tenant_id
     AND pr.td_database = sb.physical_db
     AND pr.td_subtable = sb.physical_subtable
    JOIN replica_signals rs
      ON rs.tenant_id = sb.tenant_id
     AND sb.signal_id IS NULL AND sb.canonical_source_id = 'sig:' || rs.center_id::text
     AND sb.policy_config_json->>'source_origin'='REPLICA'
     AND sb.policy_config_json->>'origin_installation_id'=rs.origin_installation_id::text
     AND rs.accessible AND rs.status='ACTIVE'
    JOIN fleet_installations fi ON fi.tenant_id=rs.tenant_id AND fi.origin_installation_id=rs.origin_installation_id
      AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
    JOIN replica_identity_map im ON im.tenant_id=rs.tenant_id AND im.center_id=rs.center_id
      AND im.origin_installation_id=rs.origin_installation_id AND im.origin_id=rs.origin_id
      AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='signal'
    WHERE sb.tenant_id = :tenant_id
      AND sb.status = 'ACTIVE'
      AND sb.source_kind = 'signal'
      AND so.status='ACTIVE' AND pso.status='ACTIVE'
      AND rs.center_id=ANY(CAST(:ids AS uuid[]))
    ORDER BY sb.physical_db, sb.physical_subtable, sb.target_column, sb.id
"""

_STATE_SELECT_SQL = """
    SELECT binding_key, data_epoch, last_value_canon, last_quality, last_is_null,
           last_identity, last_ts, sequence, updated_at
    FROM storage_field_state
    WHERE tenant_id = :tenant_id AND binding_key = ANY(CAST(:keys AS text[]))
    ORDER BY binding_key
    FOR UPDATE
"""

_OUTBOX_INSERT_SQL = """
    INSERT INTO storage_record_outbox
        (tenant_id, physical_db, physical_subtable, event_key, ts, data_epoch, payload_json)
    SELECT :tenant_id, t.db, t.sub, t.ekey, t.ts, t.epoch, CAST(t.payload AS jsonb)
    FROM unnest(CAST(:dbs AS text[]), CAST(:subs AS text[]), CAST(:ekeys AS text[]),
                CAST(:tss AS timestamptz[]), CAST(:epochs AS bigint[]), CAST(:payloads AS text[]))
         AS t(db, sub, ekey, ts, epoch, payload)
    ON CONFLICT (tenant_id, physical_db, physical_subtable, event_key) DO NOTHING
"""

_STATE_UPSERT_SQL = """
    INSERT INTO storage_field_state
        (binding_key, tenant_id, physical_db, physical_subtable, data_epoch,
         last_value_canon, last_quality, last_is_null, last_identity, last_ts, sequence, updated_at)
    SELECT t.k, :tenant_id, t.db, t.sub, t.epoch, t.val, t.q, t.is_null_v,
           t.ident, t.ts, t.seq, now()
    FROM unnest(CAST(:keys AS text[]), CAST(:dbs AS text[]), CAST(:subs AS text[]),
                CAST(:epochs AS bigint[]), CAST(:vals AS text[]), CAST(:qs AS text[]),
                CAST(:nulls AS boolean[]), CAST(:idents AS text[]),
                CAST(:tss AS timestamptz[]), CAST(:seqs AS bigint[]))
         AS t(k, db, sub, epoch, val, q, is_null_v, ident, ts, seq)
    ON CONFLICT (tenant_id, binding_key) DO UPDATE SET
        physical_db = EXCLUDED.physical_db,
        physical_subtable = EXCLUDED.physical_subtable,
        data_epoch = EXCLUDED.data_epoch,
        last_value_canon = EXCLUDED.last_value_canon,
        last_quality = EXCLUDED.last_quality,
        last_is_null = EXCLUDED.last_is_null,
        last_identity = EXCLUDED.last_identity,
        last_ts = EXCLUDED.last_ts,
        sequence = EXCLUDED.sequence,
        updated_at = now()
"""


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _parse_ts(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = parse_aware_ts(value)
        except (TypeError, ValueError):
            return None
        if moment is None:
            return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _decode_target_value(value: Any, target: ManagedBindingTarget) -> Any:
    if value is not None and str(target.value_type or "").lower() == "timestamp" and isinstance(value, str):
        return _parse_ts(value) or value
    return value


def _canonical_state_value(value: Any) -> str:
    # Legacy hook/UI diagnostic shape: canonical JSON of {"v": value}; numbers/strings/bools/null
    # round-trip identically to the old hook so an already-persisted baseline is not repeated.
    return canonical_json({"v": _json_safe(value)})


def _decode_legacy_canonical(raw: Any) -> tuple[bool, Any]:
    if raw is None:
        return False, None
    text = str(raw)
    parsed: Any = _MISSING
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        parsed = _MISSING
    if isinstance(parsed, dict) and set(parsed) == {"v"}:
        return True, parsed["v"]
    if text == "null":
        return True, None
    if text.startswith("b:") and text[2:] in {"0", "1"}:
        return True, text[2:] == "1"
    if text.startswith("n:"):
        try:
            number = float(text[2:])
        except ValueError:
            return False, None
        if text[2:].lstrip("-").isdigit() and "." not in text[2:]:
            return True, int(text[2:])
        return True, number
    if text.startswith("s:"):
        return True, text[2:]
    if text.startswith("j:"):
        try:
            return True, json.loads(text[2:])
        except ValueError:
            return False, None
    if parsed is not _MISSING:
        return True, parsed
    return False, None


def _state_key(target: ManagedBindingTarget) -> str:
    """Durable state identity shared with the model recorder and the legacy live hook."""
    return f"{target.td_database}.{target.td_subtable}:{target.field_key}"


def _serialize_state(state: ManagedSeriesState, target: ManagedBindingTarget) -> dict[str, Any]:
    envelope = {
        "v": 1,
        "value": _json_safe(state.last_recorded_value),
        "quality": state.last_recorded_quality,
        "reason": state.last_recorded_reason,
        "source_revision": int(state.last_source_revision),
        "policy_version": int(state.last_policy_version),
        "acquired_at": _iso(state.last_acquired_ts),
        "ts": _iso(state.last_recorded_ts),
        "bucket_idx": state.last_bucket_idx,
        "valid_value": _json_safe(state.last_valid_value),
        "valid_quality": state.last_valid_quality,
        "valid_ts": _iso(state.last_valid_ts),
        "event_uid": state.last_event_uid,
        "has_baseline": bool(state.has_baseline),
        "mode": getattr(target.mode, "value", str(target.mode)),
    }
    return {
        "last_value_canon": _canonical_state_value(state.last_recorded_value),
        "last_quality": state.last_recorded_quality,
        "last_is_null": state.last_recorded_value is None,
        "last_identity": _STATE_ENVELOPE_PREFIX + canonical_json(envelope),
        "last_ts": state.last_recorded_ts,
    }


def _encode_state_envelope(durable: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not durable:
        return None
    raw = durable.get("last_identity")
    if not isinstance(raw, str) or not raw.startswith(_STATE_ENVELOPE_PREFIX):
        return None
    try:
        envelope = json.loads(raw[len(_STATE_ENVELOPE_PREFIX):])
    except (TypeError, ValueError):
        return None
    return envelope if isinstance(envelope, dict) else None


def _seed_evaluator_state(
    evaluator: DefaultRecordingPolicyEvaluator,
    *,
    tenant_id: UUID,
    target: ManagedBindingTarget,
    durable: Mapping[str, Any] | None,
    active_epoch: int,
) -> None:
    """Restore one durable series baseline before evaluating a new Live sample."""
    if durable is None:
        evaluator.seed_series_state_from_row(tenant_id, target, None, active_epoch=active_epoch)
        return
    row_epoch = int(durable.get("data_epoch") or 1)
    if row_epoch != int(active_epoch):
        # Same semantics as seed_series_state_from_row: no baseline from an older epoch.
        evaluator.seed_series_state_from_row(tenant_id, target, {"data_epoch": row_epoch}, active_epoch=active_epoch)
        return
    envelope = _encode_state_envelope(durable)
    if envelope is not None:
        recorded_ts = _parse_ts(envelope.get("ts") or durable.get("last_ts"))
        acquired_ts = _parse_ts(envelope.get("acquired_at")) or recorded_ts
        quality = str(envelope.get("quality") or durable.get("last_quality") or "GOOD").upper()
        row = {
            "data_epoch": row_epoch,
            "ts": recorded_ts,
            "acquired_at": acquired_ts,
            "raw_quality": quality,
            "reason_code": envelope.get("reason"),
            "event_uid": envelope.get("event_uid"),
            "source_event_uid": envelope.get("event_uid"),
            target.field_key: _decode_target_value(envelope.get("value"), target),
        }
        evaluator.seed_series_state_from_row(tenant_id, target, row, active_epoch=active_epoch)
        state = evaluator.get_series_state(tenant_id, target.dataset_id, target.series_key)
        if state is not None:
            state.last_recorded_reason = envelope.get("reason")
            state.last_source_revision = int(envelope.get("source_revision") or target.source_revision)
            state.last_policy_version = int(envelope.get("policy_version") or target.policy_version)
            if envelope.get("has_baseline") is False:
                state.has_baseline = False
            if acquired_ts is not None:
                state.last_acquired_ts = acquired_ts
            if envelope.get("bucket_idx") is not None:
                state.last_bucket_idx = int(envelope["bucket_idx"])
            state.last_valid_value = _decode_target_value(envelope.get("valid_value"), target)
            state.last_valid_quality = envelope.get("valid_quality")
            state.last_valid_ts = _parse_ts(envelope.get("valid_ts"))
            state.last_event_uid = envelope.get("event_uid")
        return
    # A row written by the old live hook or the model recorder has no envelope and may not carry
    # a source timestamp (last_ts is NULL). Without a trusted source time, start from a fresh
    # baseline instead of treating every later sample as late relative to Center updated_at.
    ok, value = _decode_legacy_canonical(durable.get("last_value_canon"))
    if not ok:
        evaluator.seed_series_state_from_row(tenant_id, target, None, active_epoch=active_epoch)
        return
    recorded_ts = _parse_ts(durable.get("last_ts"))
    row = {
        "data_epoch": row_epoch,
        "ts": recorded_ts,
        "acquired_at": recorded_ts,
        "raw_quality": durable.get("last_quality") or "GOOD",
        "reason_code": None,
        "event_uid": None,
        target.field_key: value,
    }
    evaluator.seed_series_state_from_row(tenant_id, target, row, active_epoch=active_epoch)


async def _load_state_rows(
    session: AsyncSession,
    tenant_id: UUID,
    targets: Sequence[ManagedBindingTarget],
) -> dict[str, dict[str, Any]]:
    keys = sorted({_state_key(target) for target in targets})
    if not keys:
        return {}
    rows = await fetch_all(session, _STATE_SELECT_SQL, {"tenant_id": tenant_id, "keys": keys})
    return {str(row["binding_key"]): dict(row) for row in rows}


def _canonical_observation_value_type(raw: Any, value: Any) -> str:
    value_type = normalize_value_type(str(raw or ""))
    if value_type in VALID_VALUE_TYPES:
        return value_type
    # Storage/TDengine-style aliases ("VARCHAR", "DOUBLE", "timestamp", ...) are not canonical
    # observation types; choose a valid transport type while the managed target applies its own
    # typed coercion (transform/columns) exactly as the ingestion pipeline does.
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int64"
    if isinstance(value, float):
        return "float64"
    if isinstance(value, str):
        return "string"
    if value is None:
        return "string"
    return "json"


def _outbox_event_key(write: ManagedSubtableWrite) -> str:
    raw = canonical_json({
        "v": 1,
        "db": write.target.td_database,
        "sub": write.target.td_subtable,
        "field": write.target.field_key,
        "event_uid": write.event_uid,
        "ts": _iso(write.ts),
        "epoch": int(write.data_epoch),
        "record_kind": write.record_kind,
    })
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _insert_outbox_rows(
    session: AsyncSession,
    tenant_id: UUID,
    writes: Sequence[ManagedSubtableWrite],
) -> int:
    if not writes:
        return 0
    dbs: list[str] = []
    subs: list[str] = []
    ekeys: list[str] = []
    tss: list[datetime] = []
    epochs: list[int] = []
    payloads: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for write in writes:
        key = (write.target.td_database, write.target.td_subtable, _outbox_event_key(write))
        if key in seen:
            continue
        seen.add(key)
        item = write.to_subtable_item()
        columns = {str(name): value for name, value in zip(item.columns, item.values)}
        payload = json.dumps(
            SMR.encode_columns(columns),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
        dbs.append(write.target.td_database)
        subs.append(write.target.td_subtable)
        ekeys.append(key[2])
        tss.append(write.ts)
        epochs.append(int(write.data_epoch))
        payloads.append(payload)
    if not payloads:
        return 0
    await execute(session, _OUTBOX_INSERT_SQL, {
        "tenant_id": tenant_id,
        "dbs": dbs,
        "subs": subs,
        "ekeys": ekeys,
        "tss": tss,
        "epochs": epochs,
        "payloads": payloads,
    })
    return len(payloads)


async def _upsert_signal_states(
    session: AsyncSession,
    tenant_id: UUID,
    entries: Sequence[tuple[ManagedBindingTarget, ManagedSeriesState, int]],
) -> int:
    if not entries:
        return 0
    keys: list[str] = []
    dbs: list[str] = []
    subs: list[str] = []
    epochs: list[int] = []
    vals: list[str] = []
    qualities: list[str | None] = []
    nulls: list[bool] = []
    idents: list[str] = []
    tss: list[datetime | None] = []
    seqs: list[int] = []
    for target, state, sequence in entries:
        serialized = _serialize_state(state, target)
        keys.append(_state_key(target))
        dbs.append(target.td_database)
        subs.append(target.td_subtable)
        epochs.append(int(state.last_data_epoch))
        vals.append(serialized["last_value_canon"])
        qualities.append(serialized["last_quality"])
        nulls.append(bool(serialized["last_is_null"]))
        idents.append(serialized["last_identity"])
        tss.append(serialized["last_ts"])
        seqs.append(int(sequence))
    await execute(session, _STATE_UPSERT_SQL, {
        "tenant_id": tenant_id,
        "keys": keys,
        "dbs": dbs,
        "subs": subs,
        "epochs": epochs,
        "vals": vals,
        "qs": qualities,
        "nulls": nulls,
        "idents": idents,
        "tss": tss,
        "seqs": seqs,
    })
    return len(keys)


async def _record_signal_samples(
    session: AsyncSession,
    tenant_id: UUID,
    samples: Sequence[tuple[UUID, LiveSample, str, str | None]],
) -> int:
    if not samples:
        return 0
    from factorix.application.ingestion.catalog import signal_binding_write_active

    ids = sorted({mapped_id for mapped_id, *_ in samples})
    ids_set = set(ids)
    rows = await fetch_all(session, _SIGNAL_BINDINGS_SQL, {
        "tenant_id": tenant_id,
        "ids": ids,
        "canonical_ids": [f"sig:{sid}" for sid in ids],
    })
    entries_by_signal: dict[UUID, list[tuple[ManagedBindingTarget, Mapping[str, Any]]]] = {}
    resource_by_signal: dict[UUID, UUID] = {}
    for raw_row in rows:
        row = dict(raw_row)
        mapped_id: UUID | None = None
        if row.get("signal_id") is not None:
            try:
                candidate = UUID(str(row["signal_id"]))
            except (TypeError, ValueError):
                candidate = None
            if candidate in ids_set:
                mapped_id = candidate
        if mapped_id is None and row.get("canonical_source_id"):
            canonical = str(row["canonical_source_id"])
            if canonical.startswith("sig:"):
                try:
                    candidate = UUID(canonical[4:])
                except ValueError:
                    candidate = None
                if candidate in ids_set:
                    mapped_id = candidate
        if mapped_id is None:
            continue
        if not signal_binding_write_active(row):
            continue  # Contract H7: paused/retired subtable or STABLE never receives rows.
        try:
            from factorix.modules.storage_bindings import normalize_source_type

            raw_type = row.get("data_type") or row.get("source_data_type")
            if raw_type:
                row["data_type"] = normalize_source_type(raw_type)
            target = build_managed_target_from_storage_binding(row)
        except Exception as exc:  # noqa: BLE001 - one invalid binding must not poison the batch
            log.warning("Skipping Live storage binding %s: invalid definition (%s)", row.get("binding_id"), type(exc).__name__)
            continue
        entries_by_signal.setdefault(mapped_id, []).append((target, row))
        if row.get("resource_id"):
            try:
                resource_by_signal[mapped_id] = UUID(str(row["resource_id"]))
            except (TypeError, ValueError):
                pass
    if not entries_by_signal:
        return 0

    all_target_entries = [
        (mapped_id, target, row)
        for mapped_id, entries in entries_by_signal.items()
        for target, row in entries
    ]
    durable = await _load_state_rows(session, tenant_id, [target for _, target, _ in all_target_entries])
    epoch_by_signal = {mapped_id: int(sample.source_epoch) for mapped_id, sample, *_ in samples}
    evaluator = DefaultRecordingPolicyEvaluator(write_operational=False)
    seeded: set[tuple[UUID, UUID, str]] = set()
    for mapped_id, target, _row in all_target_entries:
        state_identity = (tenant_id, target.dataset_id, target.series_key)
        if state_identity in seeded:
            continue
        seeded.add(state_identity)
        _seed_evaluator_state(
            evaluator,
            tenant_id=tenant_id,
            target=target,
            durable=durable.get(_state_key(target)),
            active_epoch=epoch_by_signal.get(mapped_id, int(samples[0][1].source_epoch)),
        )

    all_writes: list[ManagedSubtableWrite] = []
    for mapped_id, sample, value_type, _unit in samples:
        entries = entries_by_signal.get(mapped_id)
        if not entries:
            continue
        targets = [target for target, _row in entries]
        first_target = targets[0]
        obs = CanonicalObservation(
            event_uid=sample.event_uid,
            tenant_id=tenant_id,
            signal_id=mapped_id,
            resource_id=resource_by_signal.get(mapped_id) or first_target.resource_id or mapped_id,
            acquired_at=sample.acquired_at,
            source_time=sample.source_time,
            value_type=_canonical_observation_value_type(value_type, sample.value),
            value=sample.value,
            quality=Quality(str(sample.quality or "BAD").upper()),
            origin=Origin.LIVE,
            data_epoch=int(sample.source_epoch),
            config_revision=1,
            source_sequence=sample.sample_seq,
            quality_reason=None,
        )
        detailed = evaluator.evaluate_for_targets(
            obs,
            targets=targets,
            active_epoch=int(sample.source_epoch),
        )
        all_writes.extend(detailed.writes)

    state_entries: dict[str, tuple[ManagedBindingTarget, ManagedSeriesState, int]] = {}
    for _mapped_id, target, _row in all_target_entries:
        state = evaluator.get_series_state(tenant_id, target.dataset_id, target.series_key)
        if state is None or not (state.has_baseline or state.last_recorded_ts is not None):
            continue
        key = _state_key(target)
        previous = durable.get(key) or {}
        previous_sequence = int(previous.get("sequence") or 0)
        written = sum(
            1
            for write in all_writes
            if write.target.dataset_id == target.dataset_id
            and write.target.series_key == target.series_key
            and write.target.field_key == target.field_key
        )
        state_entries[key] = (target, state, previous_sequence + written)

    await _insert_outbox_rows(session, tenant_id, all_writes)
    await _upsert_signal_states(session, tenant_id, list(state_entries.values()))
    return len(all_writes)


async def _record_model_samples(
    session: AsyncSession,
    tenant_id: UUID,
    samples: Sequence[tuple[UUID, LiveSample, str, str | None]],
) -> int:
    if not samples:
        return 0
    targets = await SMR.load_targets(session, tenant_id, fresh=True)
    modeled: list[tuple[UUID, LiveSample, set[str]]] = []
    for mapped_id, sample, _value_type, _unit in samples:
        if sample.field_path is not None:
            continue  # Live Managed recording only accepts full model bodies.
        model_targets = targets.get(str(mapped_id)) or []
        if not model_targets:
            continue
        if not isinstance(sample.value, Mapping):
            continue
        paths = {
            binding.path
            for target in model_targets
            for binding in target.bindings
            if binding.model_id == str(mapped_id)
        }
        if paths:
            modeled.append((mapped_id, sample, paths))
    if not modeled:
        return 0
    model_ids = sorted({mapped_id for mapped_id, _sample, _paths in modeled})
    revision_rows = await fetch_all(
        session,
        """
        SELECT center_id, revision
        FROM replica_models
        WHERE tenant_id = :tenant_id AND center_id = ANY(CAST(:ids AS uuid[]))
        """,
        {"tenant_id": tenant_id, "ids": model_ids},
    )
    revisions = {
        str(row["center_id"]): int(row.get("revision") or 1)
        for row in revision_rows
    }
    by_epoch: dict[int, list[SMR.ModelResult]] = {}
    for mapped_id, sample, paths in modeled:
        quality = str(sample.quality or "BAD").upper()
        result = SMR.ModelResult(
            model_id=str(mapped_id),
            model_revision=revisions.get(str(mapped_id), 1),
            sampled_at=sample.acquired_at,
            body=dict(sample.value),
            field_quality={path: (quality, None) for path in paths},
            # Live wire has no per-field source timestamps; the body source_timestamp remains the
            # authoritative MODEL_BODY time (same as the legacy replicated snapshot hook).
            field_source_ts={},
        )
        by_epoch.setdefault(int(sample.source_epoch), []).append(result)
    recorded = 0
    for epoch, results in sorted(by_epoch.items()):
        recorded += int(await SMR.capture_model_results(session, tenant_id, results, epoch=epoch, targets=targets) or 0)
    return recorded


async def record_live_managed_samples(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    samples: Sequence[tuple[UUID, LiveSample, str, str | None]],
) -> dict[str, int]:
    """Record newly committed Live samples into durable Managed recording outboxes.

    ``samples`` must contain only rows that were actually committed by the caller's Live apply;
    skipped/retransmitted samples never reach this function, so no duplicate or synthetic rows
    are emitted. All state/outbox writes use ``session`` without committing: the caller owns the
    transaction and rolls back everything on failure.
    """
    if not samples:
        return {"signal": 0, "model": 0}
    signal_samples = [item for item in samples if item[1].source_kind == "signal"]
    model_samples = [item for item in samples if item[1].source_kind == "model"]
    signal_count = await _record_signal_samples(session, tenant_id, signal_samples) if signal_samples else 0
    model_count = await _record_model_samples(session, tenant_id, model_samples) if model_samples else 0
    return {"signal": signal_count, "model": model_count}
