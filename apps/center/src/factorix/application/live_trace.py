"""Opt-in, value-free timing samples. No durable queue or network side effects.

FACTORIX_LIVE_TRACE=1 writes compact records in batches of at most 32 signals.
T2/D2 rows are [event digest, signal digest, source_time_us, last_acquired_at_us].
K2/K5 rows are [client identity digest, event digest]. C3 rows are
[previous event digest, replacement event digest, current-session state]. Other rows contain event digests only. D2 and D5 are successful transactions
that did not advance the signal. A missing trace is never proof of a discard.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID
from typing import Any, Iterable

ENABLED = os.environ.get("FACTORIX_LIVE_TRACE") == "1"
_PREFIX = "FACTORIX_LIVE_TRACE_V1 "


def _us(value: datetime) -> int:
    return round(value.timestamp() * 1_000_000)


def _digest(*fields: Any) -> str:
    data = json.dumps(fields, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()[:24]


def _emit(stage: str, tenant: Any, at: int, lane: str, rows: Iterable[Any]) -> None:
    meta = {"stage": stage, "us": at, "lane": lane, "tenant": _digest(str(tenant))}
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) == 32:
            _write(meta, batch)
            batch.clear()
    if batch:
        _write(meta, batch)


def _write(meta: dict, rows: list) -> None:
    line = json.dumps({**meta, "rows": rows}, separators=(",", ":"))
    sys.stdout.write(_PREFIX + line + "\n")
    sys.stdout.flush()


def local_event(tenant: Any, row: dict) -> str | None:
    """The exact T2 event identity, never a timestamp-only approximation."""
    try:
        uid = str(row.get("event_uid") or row.get("observation_id") or "")[:256]
        received = row.get("received_time")
        if not uid or not isinstance(received, datetime) or row.get("data_epoch") is None:
            return None
        signal = _digest(str(tenant), str(row["signal_id"]))
        return _digest(signal, row["data_epoch"], _us(received), row.get("source_sequence"), uid)
    except (KeyError, TypeError, ValueError):
        return None

def replica_event(origin_tenant: Any, origin_signal: Any, epoch: Any, received: Any, evidence: Any) -> str | None:
    """The exact T5 identity, only for committed Live evidence."""
    try:
        if not isinstance(evidence, dict) or evidence.get("live_version") != 1 or not evidence.get("event_uid"):
            return None
        if not isinstance(received, datetime) or not origin_tenant or not origin_signal:
            return None
        signal = _digest(str(origin_tenant), str(origin_signal))
        return _digest(signal, int(epoch), _us(received), evidence.get("source_sequence"), evidence["event_uid"])
    except (TypeError, ValueError):
        return None


def client_key(point_id: Any, epoch: Any, sample_id: Any, *, version: Any = None,
               acquired_at: datetime | None = None, replica: bool = False) -> str | None:
    """Hash only the exact public sample identity, never a value or timestamp alone.

    Local observation IDs are generated as UUID4. Remote source UIDs are supplied
    by the source, so require sequence and acquisition time as well.
    """
    try:
        point = str(UUID(str(point_id)))
        if point != str(point_id) or type(epoch) is not int or epoch < 1 or not sample_id:
            return None
        sample = str(sample_id)
        if len(sample) > 256:
            return None
        if replica:
            if type(version) is not int or version < 0 or not isinstance(acquired_at, datetime):
                return None
            if acquired_at.tzinfo is None:
                return None
            elapsed = acquired_at.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
            micros = elapsed // timedelta(microseconds=1)
            return _digest(point, epoch, sample, version, micros)
        # Do not treat arbitrary source identifiers as internally generated observations.
        observation = UUID(sample)
        if str(observation) != sample or observation.version != 4:
            return None
        return _digest(point, epoch, sample)
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None


def edge_commit(tenant: Any, rows: list[dict], changed: set) -> None:
    if not ENABLED:
        return
    try:
        at = time.time_ns() // 1000

        def item(row: dict) -> list:
            signal = _digest(str(tenant), str(row["signal_id"]))
            # latest_state persists the first 256 characters of event_uid.
            uid = row["event_uid"][:256] or str(row["observation_id"])
            key = _digest(signal, row["data_epoch"], _us(row["received_time"]), row["source_sequence"], uid)
            source = row["source_time"]
            return [key, signal, _us(source) if source else None, _us(row["last_acquired_at"])]

        for advanced, stage in ((True, "T2"), (False, "D2")):
            _emit(stage, tenant, at, "latest", (item(r) for r in rows if (r["signal_id"] in changed) == advanced))

        def keys():
            for row in rows:
                if row["signal_id"] not in changed:
                    continue
                key = client_key(row["signal_id"], int(row["data_epoch"]), row.get("observation_id"))
                event = local_event(tenant, row)
                if key and event:
                    yield [key, event]

        _emit("K2", tenant, at, "latest", keys())
    except Exception:
        # Diagnostics must never change commit, broker acknowledgement or retry behavior.
        return


def _events(tenant: Any, samples: Iterable[Any]) -> Iterable[str]:
    for sample in samples:
        if sample.source_kind == "signal":
            signal = _digest(str(tenant), sample.source_id)
            yield _digest(signal, sample.source_epoch, _us(sample.received_time), sample.sample_seq, sample.event_uid)


def frame(tenant: Any, samples: Iterable[Any], *, snapshot: bool, sent_us: int | None = None,
          received: datetime | None = None) -> None:
    if not ENABLED:
        return
    try:
        lane = "snapshot" if snapshot else "live"
        if received is not None:
            _emit("T4", tenant, _us(received), lane, _events(tenant, samples))
        elif sent_us is not None:
            _emit("T3", tenant, sent_us, lane, _events(tenant, samples))
    except Exception:
        return


def center_commit(tenant: Any, authorized: list, changed: tuple, *, snapshot: bool) -> None:
    if not ENABLED:
        return
    try:
        at = time.time_ns() // 1000
        updated = set(changed)
        for advanced, stage in ((True, "T5"), (False, "D5")):
            samples = (sample for mapped, sample, *_ in authorized if (mapped in updated) == advanced)
            _emit(stage, tenant, at, "snapshot" if snapshot else "live", _events(tenant, samples))

        def keys():
            for mapped, sample, *_ in authorized:
                if mapped not in updated or sample.source_kind != "signal":
                    continue
                key = client_key(mapped, sample.source_epoch, sample.event_uid, version=sample.sample_seq,
                                 acquired_at=sample.acquired_at, replica=True)
                event = next(_events(tenant, [sample]), None)
                if key and event:
                    yield [key, event]

        _emit("K5", tenant, at, "snapshot" if snapshot else "live", keys())
    except Exception:
        return


def replaced(tenant: Any, previous: Any, replacement: Any, state: str) -> None:
    """Observe a dirty-map replacement. State describes this session, never delivery or loss."""
    if not ENABLED or state not in {"PENDING", "IN_FLIGHT", "UNKNOWN"}:
        return
    try:
        old = next(_events(tenant, [previous]), None)
        new = next(_events(tenant, [replacement]), None)
        if old and new and old != new:
            _emit("C3", tenant, time.time_ns() // 1000, "replacement", [[old, new, state]])
    except Exception:
        return
