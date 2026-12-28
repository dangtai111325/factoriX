"""Cross-store cutoff checks for offline recovery drills. No live recovery entrypoint."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .archive import ArchiveWriter, utc_now_iso
from .barrier import Lease, MaintenanceBarrier
from .errors import GuardError
from .manifest import ARCHIVE_VERSION, COMPONENT_KEYS


@dataclass(frozen=True)
class Inventory:
    """Bounded identities supplied by a reader. Values are canonical payload digests."""
    rows: tuple[tuple[str, str], ...]


def reconcile_events(
    *,
    recorded: Inventory,
    queue: Inventory,
    spool: Inventory,
    expected: Inventory,
    outbox: dict[str, str],
) -> dict[str, tuple[str, ...]]:
    """Classify only. Never emit messages or automatically retry an uncertain side effect."""
    seen: dict[str, str] = {}
    duplicates = set()
    for inventory in (recorded, queue, spool):
        within = set()
        for uid, digest in inventory.rows:
            if not uid or not digest or uid in within:
                raise GuardError("missing or repeated identity inside one source")
            within.add(uid)
            if uid in seen:
                if seen[uid] != digest:
                    raise GuardError("conflicting payloads for the same identity")
                duplicates.add(uid)
            seen[uid] = digest
    if len(dict(expected.rows)) != len(expected.rows) or seen != dict(expected.rows):
        raise GuardError("event set differs from the pre-cutoff ledger")
    if set(outbox) - set(seen):
        raise GuardError("output references an unknown event")
    if set(outbox.values()) - {"SENT", "SENDING", "PENDING", "FAILED"}:
        raise GuardError("unknown outbox disposition")
    stored = set(dict(recorded.rows))
    return {
        "already_recorded": tuple(sorted(stored)),
        "pending_ingest": tuple(sorted(set(seen) - stored)),
        "overlap": tuple(sorted(duplicates)),
        "suppress": tuple(sorted(uid for uid, state in outbox.items() if state == "SENT")),
        "review": tuple(sorted(uid for uid, state in outbox.items() if state != "SENT")),
    }


def capture_drill(
    writer: ArchiveWriter,
    barrier: MaintenanceBarrier,
    lease: Lease,
    *,
    readers: dict[str, Callable[[ArchiveWriter], tuple[dict[str, Any], dict[str, Any]]]],
    assert_quiescent: Callable[[], None],
) -> dict[str, Any]:
    """Capture all five stores under one lease; refuse stale or replaced acknowledgements.

    The caller must stop admission, drain and attest the source processes first.
    A lease alone cannot halt an external publisher. The cold payload is always
    marked staged until application-wide host lifecycle support is available.
    """
    if set(readers) != set(COMPONENT_KEYS):
        raise GuardError("all five recovery readers are required")
    participants = {"acquisition", "ingestion", "scheduler", "replication", "output"}
    if set(lease.required_participants) != participants:
        raise GuardError("all writer acknowledgements are required")
    start = utc_now_iso()
    initial = barrier.assert_snapshot_ready(lease)
    components: dict[str, dict] = {}
    targets: dict[str, dict] = {}

    def checkpoint():
        assert_quiescent()
        barrier.assert_snapshot_ready(lease, expected_pause_ids=initial["pause_ids"])

    checkpoint()
    for key in COMPONENT_KEYS:
        lease = barrier.heartbeat(lease)
        component, target = readers[key](writer)
        if component.get("status") != "BACKED_UP" or not component.get("files"):
            raise GuardError("a required store did not supply a payload")
        components[key] = component
        targets[key] = target
        checkpoint()
    components["rmq"].setdefault("details", {})["staged"] = True
    components["rmq"]["reason"] = "Isolated cold broker drill only. No production restore authorization."
    return writer.finish(
        components=components,
        source={"targets": targets},
        cutoff={"started_at": start, "completed_at": utc_now_iso(), "epoch": lease.epoch,
                "paused": sorted(initial["acknowledged"])},
        restore={"compatibility": {"min_archive_version": ARCHIVE_VERSION,
                                   "postgres_major": targets["postgres"]["postgres_major"],
                                   "fresh_target_required": True, "clean_supported": False,
                                   "target_allow_marker_required": True}},
        allow_partial=True,
    )
