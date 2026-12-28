"""Coordination must fail closed even inside an explicitly opted-in drill."""
from __future__ import annotations

from unittest.mock import Mock

import pytest

from tools.recovery.barrier import BarrierParticipant, MaintenanceBarrier
from tools.recovery.coordination import Inventory, capture_drill, reconcile_events
from tools.recovery.errors import BarrierError, GuardError
from tools.recovery.manifest import COMPONENT_KEYS


def _inventory(**changes):
    return dict({
        "recorded": Inventory((("done", "1"),)),
        "queue": Inventory((("new", "2"),)),
        "spool": Inventory((("new", "2"), ("done", "1"))),
        "expected": Inventory((("done", "1"), ("new", "2"))),
        "outbox": {"done": "SENT", "new": "PENDING"},
    }, **changes)


def test_each_event_once_and_no_automatic_send():
    assert reconcile_events(**_inventory()) == {
        "already_recorded": ("done",), "pending_ingest": ("new",),
        "overlap": ("done", "new"), "suppress": ("done",), "review": ("new",),
    }


@pytest.mark.parametrize("invalid", [
    {"expected": Inventory((("new", "2"),))},
    {"expected": Inventory((("new", "2"), ("new", "2"), ("done", "1")))},
    {"queue": Inventory((("new", "2"), ("new", "2")))},
    {"queue": Inventory((("new", "different"),))},
    {"queue": Inventory((("", "2"),))},
    {"queue": Inventory((("new", ""),))},
    {"spool": Inventory(()), "queue": Inventory(())},
    {"outbox": {"unknown": "SENT"}},
    {"outbox": {"done": "UNRECOGNIZED"}},
])
def test_inconsistent_inventory_rejected(invalid):
    with pytest.raises(GuardError):
        reconcile_events(**_inventory(**invalid))


@pytest.mark.parametrize("fault", ["reader", "participant", "no_ack", "ack_replaced", "no_payload", "resumed"])
def test_cutoff_faults_never_finalize(tmp_path, fault):
    barrier = MaintenanceBarrier(tmp_path / "barrier")
    names = ["acquisition", "ingestion", "scheduler", "replication", "output"]
    if fault == "participant":
        names.pop()
    actors = [BarrierParticipant(barrier, name) for name in names]
    for actor in actors:
        actor.register()
    lease = barrier.acquire(holder="drill", required_participants=names)
    for actor in actors:
        if actor is not actors[-1] or fault != "no_ack":
            actor.ack_pause(lease)
    writer = Mock()
    reads = []

    def reader(_):
        reads.append(1)
        if fault == "ack_replaced":
            actors[0].ack_pause(lease)
        return {"files": [] if fault == "no_payload" else ["example"], "status": "BACKED_UP"}, {}

    def check():
        if fault == "resumed" and reads:
            raise GuardError("broker resumed")

    readers = dict.fromkeys(COMPONENT_KEYS, reader)
    if fault == "reader":
        readers.pop("rmq")
    with pytest.raises((BarrierError, GuardError)):
        capture_drill(writer, barrier, lease, readers=readers, assert_quiescent=check)
    writer.finish.assert_not_called()
    assert len(reads) == int(fault in ("ack_replaced", "no_payload", "resumed"))
