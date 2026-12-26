"""Opt-in, value-free timing samples. No durable queue or network side effects.

FACTORIX_LIVE_TRACE=1 writes compact records in batches of at most 32 signals.
T2/D2 rows are [event digest, signal digest, source_time_us, last_acquired_at_us].
Other rows contain event digests only. D2 and D5 are successful transactions
that did not advance the signal. A missing trace is never proof of a discard.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime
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
    except Exception:
        return
