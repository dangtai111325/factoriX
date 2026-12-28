"""Commit latest state, connection liveness and notifications in one transaction."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from itertools import chain
import json
from typing import Any
from uuid import UUID

import asyncpg

from factorix.domain.canonical import intern_uuid
from factorix.modules.common import iso_ms
from factorix.modules.providers import LiveSignalRecord
from factorix.application.health.health_service import note_samples_pg

from factorix.application.ingestion.common import _json_val
from factorix.application.ingestion.notify import (
    NOTIFY_CHANNEL_HEALTH,
    NOTIFY_CHANNEL_STREAM,
    _emit_chunked_notify,
    _latest_ids_payloads,
)


@dataclass(frozen=True, slots=True)
class _Transition:
    expected_id: UUID | None
    changed_at: datetime
    good: dict[str, Any] | None
    previous_key: tuple | None = None


def _same_value(left: Any, right: Any) -> bool:
    """Match JSONB equality, including nested booleans distinct from 0/1."""
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same_value(v, right[k]) for k, v in left.items())
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same_value(a, b) for a, b in zip(left, right, strict=True))
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def _latest_key(row: Mapping[str, Any]) -> tuple[int, datetime, int, str]:
    sequence = row["source_sequence"]
    uid = row["event_uid"] or str(row["observation_id"])
    return row["data_epoch"], row["received_time"], sequence if sequence is not None else -1, uid[:256]


def _fold_transitions(
    base: Mapping[str, Any] | None,
    earlier: list[dict[str, Any]],
    newest: dict[str, Any],
) -> _Transition | None:
    """Fold a sorted signal stream strictly after its persisted high-water mark."""
    key = None
    previous_value = None
    epoch = quality = changed_at = None
    reason = ""
    if base is not None:
        key = _latest_key(base)
        if _latest_key(newest) <= key:
            return None
        stored = _json_val(base["value_json"])
        if isinstance(stored, dict) and "v" in stored:
            previous_value = stored["v"]
            epoch = base["data_epoch"]
            quality = base["quality"]
            reason = base["reason_code"] or ""
        changed_at = base["last_value_changed_at"] or base["event_time"]

    good = None
    for sample in chain(earlier, (newest,)):
        if key is not None and _latest_key(sample) <= key:
            continue
        if sample["data_epoch"] != epoch:
            good = None
            changed_at = sample["event_time"]
        elif (
            sample["quality"] != quality
            or (sample["reason_code"] or "") != reason
            or not _same_value(sample["value"], previous_value)
        ):
            changed_at = sample["event_time"]
        previous_value = sample["value"]
        quality, reason, epoch = sample["quality"], sample["reason_code"] or "", sample["data_epoch"]
        if quality == "GOOD" and sample["value"] is not None:
            good = sample
    assert changed_at is not None
    return _Transition(base["observation_id"] if base else None, changed_at, good, key)


async def _read_transitions(
    conn: asyncpg.Connection, tenant_id: UUID, rows: list[dict[str, Any]],
    prior_rows: Mapping[UUID, list[dict[str, Any]]],
) -> dict[UUID, _Transition]:
    repeated = {r["signal_id"]: r for r in rows if r["signal_id"] in prior_rows}
    if not repeated:
        return {}
    # Protect existing keys against deletion. Ordinary live updates can still
    # proceed and are checked by observation_id in the UPSERT below.
    records = await conn.fetch(
        """
        SELECT signal_id, observation_id, value_json, quality, reason_code, data_epoch,
               received_time, source_sequence, event_uid, event_time, last_value_changed_at
        FROM latest_signal_state
        WHERE tenant_id = $1 AND signal_id = ANY($2::uuid[])
        ORDER BY signal_id FOR KEY SHARE
        """,
        tenant_id, list(repeated),
    )
    bases = {intern_uuid(r["signal_id"]): r for r in records}
    transitions = {}
    for sid, newest in repeated.items():
        summary = _fold_transitions(bases.get(sid), prior_rows[sid], newest)
        if summary is not None:
            transitions[sid] = summary
    return transitions


def _latest_args(
    tenant_id: UUID, now: datetime, ordered: list[dict[str, Any]], with_ingested: bool,
    transitions: Mapping[UUID, _Transition] | None = None,
) -> tuple[Any, ...]:
    sig_ids = [r["signal_id"] for r in ordered]
    res_ids = [r["resource_id"] for r in ordered]
    obs_ids = [r["observation_id"] for r in ordered]
    val_types = [r["value_type"] for r in ordered]
    val_jsons = [json.dumps({"v": r["value"]}, allow_nan=False) for r in ordered]
    units = [r["unit"] for r in ordered]
    qualities = [r["quality"] for r in ordered]
    ev_times = [r["event_time"] for r in ordered]
    rx_times = [r["received_time"] for r in ordered]
    acq_times = [r["last_acquired_at"] for r in ordered]
    src_times = [r["source_time"] for r in ordered]
    revs = [int(r["config_revision"]) for r in ordered]
    origins = [r["origin"] for r in ordered]
    epochs = [int(r["data_epoch"]) for r in ordered]
    seqs = [r["source_sequence"] for r in ordered]
    reasons = [r["reason_code"] for r in ordered]
    uids = [r["event_uid"][:256] for r in ordered]
    goods = [
        encoded if r["quality"] == "GOOD" and r["value"] is not None else None
        for r, encoded in zip(ordered, val_jsons, strict=True)
    ]
    good_times = [
        r["event_time"] if (r["quality"] == "GOOD" and r["value"] is not None) else None
        for r in ordered
    ]
    extra_args: list[Any] = [[r.get("ingested_at") for r in ordered]] if with_ingested else []
    if transitions:
        versions: dict[str, str | None] = {}
        changed_times = ev_times.copy()
        for index, sid in enumerate(sig_ids):
            summary = transitions.get(sid)
            if summary is None:
                continue
            versions[str(sid)] = str(summary.expected_id) if summary.expected_id else None
            changed_times[index] = summary.changed_at
            if goods[index] is None and summary.good is not None:
                goods[index] = json.dumps({"v": summary.good["value"]}, allow_nan=False)
                good_times[index] = summary.good["event_time"]
        extra_args.extend((json.dumps(versions), changed_times))
    return (
        tenant_id,
        now,
        sig_ids,
        res_ids,
        obs_ids,
        val_types,
        val_jsons,
        units,
        qualities,
        ev_times,
        rx_times,
        acq_times,
        src_times,
        revs,
        origins,
        epochs,
        seqs,
        reasons,
        uids,
        goods,
        good_times,
        *extra_args,
    )


@lru_cache(maxsize=4)
def _latest_sql(with_ingested: bool, folded: bool) -> str:
    ingested_col = ", ingested_at" if with_ingested else ""
    ingested_val = ", t.ingested_at" if with_ingested else ""
    ingested_arr = ", $22::timestamptz[]" if with_ingested else ""
    ingested_set = "ingested_at = EXCLUDED.ingested_at," if with_ingested else ""
    changed_col = changed_arr = changed_case = version_guard = ""
    changed_val = "t.event_time"
    if folded:
        offset = 23 if with_ingested else 22
        versions = f"${offset}::jsonb"
        changed_col = ", changed_at"
        changed_arr = f", ${offset + 1}::timestamptz[]"
        changed_val = "t.changed_at"
        changed_case = f"WHEN {versions} ? EXCLUDED.signal_id::text THEN EXCLUDED.last_value_changed_at"
        version_guard = f"""
            AND (NOT ({versions} ? EXCLUDED.signal_id::text)
                 OR ({versions} ->> EXCLUDED.signal_id::text) = latest_signal_state.observation_id::text)
        """
    return f"""
        INSERT INTO latest_signal_state (
            tenant_id, signal_id, resource_id, observation_id, value_type, value_json, unit, quality,
            event_time, received_time, source_time, config_revision, origin, last_good_value_json,
            last_good_event_time, updated_at, last_acquired_at, last_value_changed_at,
            data_epoch, source_sequence, reason_code, event_uid{ingested_col}
        )
        SELECT $1::uuid, t.signal_id, t.resource_id, t.observation_id, t.value_type, t.value_json::jsonb,
               t.unit, t.quality, t.event_time, t.received_time, t.source_time, t.config_rev, t.origin,
               t.good_json::jsonb, t.good_time, $2::timestamptz, t.last_acquired_at, {changed_val},
               t.data_epoch, t.source_seq, t.reason_code, t.event_uid{ingested_val}
        FROM unnest(
            $3::uuid[], $4::uuid[], $5::uuid[], $6::text[], $7::text[], $8::text[],
            $9::text[], $10::timestamptz[], $11::timestamptz[], $12::timestamptz[],
            $13::timestamptz[], $14::bigint[], $15::text[], $16::bigint[], $17::bigint[],
            $18::text[], $19::text[], $20::text[], $21::timestamptz[]{ingested_arr}{changed_arr}
        ) AS t(
            signal_id, resource_id, observation_id, value_type, value_json, unit,
            quality, event_time, received_time, last_acquired_at,
            source_time, config_rev, origin, data_epoch, source_seq,
            reason_code, event_uid, good_json, good_time{ingested_col}{changed_col}
        )
        ON CONFLICT (tenant_id, signal_id) DO UPDATE SET
            {ingested_set}
            resource_id = EXCLUDED.resource_id,
            observation_id = EXCLUDED.observation_id,
            value_type = EXCLUDED.value_type,
            value_json = EXCLUDED.value_json,
            unit = EXCLUDED.unit,
            quality = EXCLUDED.quality,
            event_time = EXCLUDED.event_time,
            received_time = EXCLUDED.received_time,
            source_time = EXCLUDED.source_time,
            config_revision = EXCLUDED.config_revision,
            origin = EXCLUDED.origin,
            last_acquired_at = EXCLUDED.last_acquired_at,
            last_value_changed_at = CASE
                {changed_case}
                WHEN latest_signal_state.value_json IS DISTINCT FROM EXCLUDED.value_json
                  OR latest_signal_state.quality IS DISTINCT FROM EXCLUDED.quality
                  OR COALESCE(latest_signal_state.reason_code, '') IS DISTINCT FROM COALESCE(EXCLUDED.reason_code, '')
                  OR EXCLUDED.data_epoch > latest_signal_state.data_epoch
                THEN EXCLUDED.event_time
                ELSE COALESCE(latest_signal_state.last_value_changed_at, latest_signal_state.event_time)
            END,
            data_epoch = EXCLUDED.data_epoch,
            source_sequence = EXCLUDED.source_sequence,
            reason_code = EXCLUDED.reason_code,
            event_uid = EXCLUDED.event_uid,
            last_good_value_json = CASE
                WHEN EXCLUDED.last_good_event_time IS NOT NULL THEN EXCLUDED.last_good_value_json
                WHEN EXCLUDED.data_epoch > latest_signal_state.data_epoch THEN NULL
                ELSE latest_signal_state.last_good_value_json
            END,
            last_good_event_time = CASE
                WHEN EXCLUDED.last_good_event_time IS NOT NULL THEN EXCLUDED.last_good_event_time
                WHEN EXCLUDED.data_epoch > latest_signal_state.data_epoch THEN NULL
                ELSE latest_signal_state.last_good_event_time
            END,
            updated_at = EXCLUDED.updated_at
        WHERE (EXCLUDED.data_epoch > latest_signal_state.data_epoch
           OR (
               EXCLUDED.data_epoch = latest_signal_state.data_epoch
               AND (
                   EXCLUDED.received_time,
                   COALESCE(EXCLUDED.source_sequence, -1),
                   EXCLUDED.event_uid
               ) > (
                   latest_signal_state.received_time,
                   COALESCE(latest_signal_state.source_sequence, -1),
                   COALESCE(NULLIF(latest_signal_state.event_uid, ''), latest_signal_state.observation_id::text)
               )
           )
        ) {version_guard}
        RETURNING signal_id, last_acquired_at, last_value_changed_at, data_epoch,
                  last_good_event_time,
                  CASE WHEN quality <> 'GOOD' OR value_json->>'v' IS NULL
                       THEN last_good_value_json END AS retained_good
    """


async def _commit_latest(
    conn: asyncpg.Connection, tenant_id: UUID, now: datetime,
    latest_rows: Sequence[dict[str, Any]], prior_rows: Mapping[UUID, list[dict[str, Any]]],
    with_ingested: bool,
) -> dict[UUID, dict[str, Any]]:
    """At most one write per signal. Recompute only rows lost to a concurrent writer."""
    ordered = sorted(latest_rows, key=lambda r: str(r["signal_id"]))
    committed: dict[UUID, dict[str, Any]] = {}
    for _ in range(2):
        transitions: dict[UUID, _Transition] = {}
        if prior_rows:
            transitions = await _read_transitions(conn, tenant_id, ordered, prior_rows)
            ordered = [r for r in ordered if r["signal_id"] not in prior_rows or r["signal_id"] in transitions]
            if not ordered:
                break
        results = await conn.fetch(
            _latest_sql(with_ingested, bool(transitions)),
            *_latest_args(tenant_id, now, ordered, with_ingested, transitions),
        )
        for result in results:
            sid = intern_uuid(result["signal_id"])
            metadata = dict(result)
            if transitions and (summary := transitions.get(sid)) and summary.good is not None:
                metadata["last_good_source_time"] = summary.good["source_time"]
            if sid in transitions:
                metadata["_alarm_previous_key"]=transitions[sid].previous_key
            committed[sid] = metadata
        if not transitions:
            break
        # ON CONFLICT locks even rows rejected by its WHERE clause. A second
        # READ COMMITTED statement now sees their winning values under that lock.
        ordered = [r for r in ordered if r["signal_id"] in transitions and r["signal_id"] not in committed]
        if not ordered:
            break
    else:
        raise asyncpg.SerializationError("latest state changed while locked")
    return committed


class _LatestStateStore:
    """PgIngestionStore part: latest-state reads and the batch metadata commit."""

    async def fetch_latest_values(self, tenant_id: UUID, signal_ids: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
        if self._pool is None or not signal_ids:
            return {}
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT signal_id, value_json, quality, received_time, data_epoch
                FROM latest_signal_state
                WHERE tenant_id = $1 AND signal_id = ANY($2::uuid[])
                """,
                tenant_id,
                list(signal_ids),
            )
        out: dict[UUID, dict[str, Any]] = {}
        for r in rows:
            sid = UUID(str(r["signal_id"]))
            vj = _json_val(r["value_json"])
            out[sid] = {
                "value": vj.get("v") if isinstance(vj, dict) else None,
                "quality": str(r["quality"]),
                "received_time": r["received_time"],
                "data_epoch": r["data_epoch"],
            }
        return out

    async def fetch_latest_states_for_eval(
        self, tenant_id: UUID, signal_ids: Sequence[UUID]
    ) -> dict[UUID, LiveSignalRecord]:
        if self._pool is None or not signal_ids:
            return {}
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT tenant_id, signal_id, resource_id, observation_id, event_uid, data_epoch,
                       value_type, value_json, unit, quality, reason_code,
                       event_time, last_acquired_at, last_value_changed_at, source_time,
                       config_revision, origin, last_good_value_json, last_good_event_time,
                       updated_at, received_time
                FROM latest_signal_state
                WHERE tenant_id = $1 AND signal_id = ANY($2::uuid[])
                """,
                tenant_id,
                list(signal_ids),
            )
        out: dict[UUID, LiveSignalRecord] = {}
        for r in rows:
            sid = UUID(str(r["signal_id"]))
            vj = _json_val(r["value_json"])
            gv = _json_val(r["last_good_value_json"])
            out[sid] = LiveSignalRecord(
                tenant_id=UUID(str(r["tenant_id"])),
                signal_id=sid,
                resource_id=UUID(str(r["resource_id"])),
                observation_id=UUID(str(r["observation_id"])) if r.get("observation_id") else None,
                event_uid=str(r["event_uid"]) if r.get("event_uid") else None,
                data_epoch=int(r.get("data_epoch") or 1),
                value_type=str(r["value_type"]),
                value=vj.get("v") if isinstance(vj, dict) else None,
                unit=r.get("unit"),
                raw_quality=str(r["quality"]),
                reason_code=r.get("reason_code"),
                event_time=r["event_time"],
                last_acquired_at=r.get("last_acquired_at") or r["received_time"],
                last_value_changed_at=r.get("last_value_changed_at") or r["event_time"],
                source_time=r.get("source_time"),
                config_revision=int(r.get("config_revision") or 1),
                origin=str(r.get("origin") or "LIVE"),
                last_good_value=gv.get("v") if isinstance(gv, dict) else None,
                last_good_at=r.get("last_good_event_time"),
                updated_at=r.get("updated_at"),
                received_time=r["received_time"],
            )
        return out

    async def commit_batch_metadata(
        self,
        *,
        tenant_id: UUID,
        latest_rows: Sequence[dict[str, Any]],
        prior_rows: Mapping[UUID, list[dict[str, Any]]] | None = None,
        connection_sample_times: Mapping[UUID, datetime],
        stream_events: list[dict[str, Any]],
        shadow_pg_rows: Sequence[dict[str, Any]],
        now: datetime,
        connection_ids_for_notify: Iterable[Any] | None = None,
        outbox_capture: dict[str, Any] | None = None,
    ) -> tuple[dict[UUID, dict[str, Any]], list[dict[str, Any]]]:
        """Atomically persist latest_signal_state + connection liveness + optional shadow PG + PG NOTIFY."""
        assert self._pool is not None
        returned_rows: dict[UUID, dict[str, Any]] = {}
        health_events: list[dict[str, Any]] = []
        if not (latest_rows or connection_sample_times or stream_events or shadow_pg_rows or outbox_capture):
            return returned_rows, health_events

        async with self._pool.acquire() as conn:
            async with conn.transaction():
                if self.async_latest_commit and not shadow_pg_rows:
                    await conn.execute("SET LOCAL synchronous_commit = off")
                if shadow_pg_rows:
                    await self._insert_shadow_pg(conn, tenant_id, shadow_pg_rows, now)

                if latest_rows:
                    returned_rows = await _commit_latest(
                        conn, tenant_id, now, latest_rows, prior_rows or {}, self.has_ingested_at,
                    )

                if returned_rows:
                    from factorix.application.alarms.capture import capture

                    await capture(conn,tenant_id,latest_rows,prior_rows or {},returned_rows)
                    for details in returned_rows.values():
                        details.pop("_alarm_previous_key",None)

                if connection_sample_times:
                    # Sample evidence -> HealthService, the single writer of connections.health (R2-E C2).
                    health_events.extend(await note_samples_pg(conn, tenant_id, connection_sample_times, now))

                if outbox_capture is not None:
                    from factorix.application.replication.capture import (
                        CaptureDecision,
                        OutboxCapturePermanentError,
                        _build_ingestion_capture_records,
                        capture_ingestion_batch_in_conn,
                        clear_capture_intents_in_conn,
                    )

                    decision = CaptureDecision()
                    try:
                        capture = dict(outbox_capture)
                        intents = capture.pop("intent_context", None)
                        await capture_ingestion_batch_in_conn(conn, tenant_id=tenant_id, decision=decision, **capture)
                        if intents is not None:
                            records = _build_ingestion_capture_records(**capture)
                            keys = [(r["stream_kind"], r["event_key"]) for r in records]
                            await conn.execute("SET LOCAL synchronous_commit = on")
                            await clear_capture_intents_in_conn(conn, tenant_id=tenant_id, captured_keys=keys, **intents)
                    except Exception as exc:
                        if self.is_retryable_pg_error(exc):
                            raise
                        raise OutboxCapturePermanentError("Durable outbox capture failed", decision) from exc

                if self.notify_format == "v2":
                    # Compact v2: committed signal ids only; the API bridge reads the rows itself
                    # (contract WS-Q Q1). One small NOTIFY per ~180 changed signals per batch.
                    changed_ids: list[str] = []
                    other_events: list[dict[str, Any]] = []
                    for ev in stream_events:
                        if ev.get("kind") != "latest":
                            other_events.append(ev)
                        elif intern_uuid(ev["signal_id"]) in returned_rows:
                            changed_ids.append(str(ev["signal_id"]))
                    connection_ids = sorted({str(c) for c in connection_ids_for_notify or ()})
                    max_acquired = max(
                        (r["last_acquired_at"] for r in returned_rows.values() if r.get("last_acquired_at") is not None),
                        default=None,
                    )
                    payloads = _latest_ids_payloads(tenant_id, changed_ids, connection_ids, max_acquired)
                    if payloads:
                        await conn.execute(
                            "SELECT pg_notify($1, payload) FROM unnest($2::text[]) WITH ORDINALITY AS chunks(payload, position) ORDER BY position",
                            NOTIFY_CHANNEL_STREAM,
                            payloads,
                        )
                    # CT-05: health events only on the health channel (the bridge listens to both).
                    await _emit_chunked_notify(conn, NOTIFY_CHANNEL_STREAM, other_events)
                    if health_events:
                        await _emit_chunked_notify(conn, NOTIFY_CHANNEL_HEALTH, health_events)
                    return returned_rows, health_events

                # Filter stream latest events to signals that actually advanced in latest_signal_state
                to_notify: list[dict[str, Any]] = []
                for ev in stream_events:
                    if ev.get("kind") != "latest":
                        to_notify.append(ev)
                        continue
                    sid = intern_uuid(ev["signal_id"])
                    if sid not in returned_rows:
                        continue
                    meta_row = returned_rows.get(sid) or {}
                    payload = dict(ev.get("payload") or {})
                    if meta_row.get("last_value_changed_at") is not None:
                        payload["last_value_changed_at"] = iso_ms(meta_row["last_value_changed_at"])
                    if meta_row.get("last_acquired_at") is not None:
                        payload["last_acquired_at"] = iso_ms(meta_row["last_acquired_at"])
                    if meta_row.get("data_epoch") is not None:
                        payload["data_epoch"] = int(meta_row["data_epoch"])
                    to_notify.append({**ev, "payload": payload})
                # CT-05: health events only on the health channel (the bridge listens to both).
                await _emit_chunked_notify(conn, NOTIFY_CHANNEL_STREAM, to_notify)
                if health_events:
                    await _emit_chunked_notify(conn, NOTIFY_CHANNEL_HEALTH, health_events)

        return returned_rows, health_events

    async def _insert_shadow_pg(
        self,
        conn: asyncpg.Connection,
        tenant_id: UUID,
        rows: Sequence[dict[str, Any]],
        now: datetime,
    ) -> None:
        """Optional dual-path shadow insert into PostgreSQL ``observations`` for S06 parity tests."""
        # Managed runtime never issues DDL: partitions are pre-provisioned by the maintenance job.
        from factorix.platform.settings import managed_profile_enabled

        managed = managed_profile_enabled()
        months = {(r["event_time"].year, r["event_time"].month) for r in rows}
        for year, month in sorted(months):
            part_start = datetime(year, month, 1, tzinfo=timezone.utc)
            part_end = datetime(year + 1, 1, 1, tzinfo=timezone.utc) if month == 12 else datetime(year, month + 1, 1, tzinfo=timezone.utc)
            part_name = f"observations_{year}_{month:02d}"
            if managed:
                exists = await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", f"public.{part_name}")
                if not exists:
                    raise RuntimeError(
                        f"Observation partition {part_name} is missing; managed runtime does not create DDL partitions. "
                        "Run the managed maintenance job (provision_managed_db.py apply-grants)."
                    )
                continue
            await conn.execute(
                f"CREATE TABLE IF NOT EXISTS {part_name} PARTITION OF observations "
                f"FOR VALUES FROM ('{part_start.isoformat()}') TO ('{part_end.isoformat()}')"
            )

        dedup_pairs = [(r["event_uid"], r.get("connection_id") or tenant_id) for r in rows]
        inserted_uids = await conn.fetch(
            """
            INSERT INTO ingest_dedup (tenant_id, edge_id, event_uid, first_seen_at)
            SELECT $1::uuid, t.edge_id, t.event_uid, $2::timestamptz
            FROM unnest($3::text[], $4::uuid[]) AS t(event_uid, edge_id)
            ON CONFLICT DO NOTHING
            RETURNING event_uid
            """,
            tenant_id,
            now,
            [u for u, _ in dedup_pairs],
            [e for _, e in dedup_pairs],
        )
        fresh_uids = {str(r["event_uid"]) for r in inserted_uids}
        new_rows = [r for r in rows if r["event_uid"] in fresh_uids]
        if not new_rows:
            return
        await conn.execute(
            """
            INSERT INTO observations (
                id, tenant_id, site_id, resource_id, signal_id, edge_id, connection_id, event_uid,
                event_time, received_time, source_time, value_type, value_json, unit, quality, origin,
                config_revision, provenance_json
            )
            SELECT t.id, $1::uuid, t.site_id, t.resource_id, t.signal_id, NULL, t.connection_id, t.event_uid,
                   t.event_time, t.received_time, t.source_time, t.value_type, t.value_json::jsonb, t.unit,
                   t.quality, t.origin, t.config_revision, t.provenance::jsonb
            FROM unnest(
                $2::uuid[], $3::uuid[], $4::uuid[], $5::uuid[], $6::uuid[], $7::text[],
                $8::timestamptz[], $9::timestamptz[], $10::timestamptz[], $11::text[],
                $12::text[], $13::text[], $14::text[], $15::text[], $16::bigint[], $17::text[]
            ) AS t(
                id, site_id, resource_id, signal_id, connection_id, event_uid,
                event_time, received_time, source_time, value_type,
                value_json, unit, quality, origin, config_revision, provenance
            )
            """,
            tenant_id,
            [r["observation_id"] for r in new_rows],
            [r.get("site_id") for r in new_rows],
            [r["resource_id"] for r in new_rows],
            [r["signal_id"] for r in new_rows],
            [r.get("connection_id") for r in new_rows],
            [r["event_uid"] for r in new_rows],
            [r["event_time"] for r in new_rows],
            [r["received_time"] for r in new_rows],
            [r.get("source_time") for r in new_rows],
            [r["value_type"] for r in new_rows],
            [json.dumps({"v": r["value"]}, allow_nan=False) for r in new_rows],
            [r.get("unit") for r in new_rows],
            [r["quality"] for r in new_rows],
            [r["origin"] for r in new_rows],
            [int(r["config_revision"]) for r in new_rows],
            [json.dumps(r.get("provenance") or {}, default=str) for r in new_rows],
        )
