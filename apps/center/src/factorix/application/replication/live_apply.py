"""Committed Latest version and content rules for the fenced Live receiver."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from factorix.application.replication.catalog_export import canonical_hash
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
