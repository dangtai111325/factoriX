"""Offline unit tests for maintenance barrier leases, heartbeat, fencing and participant protocol."""

from __future__ import annotations

import dataclasses
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.recovery import barrier as barrier_module
from tools.recovery.barrier import BarrierParticipant, MaintenanceBarrier
from tools.recovery.errors import (
    BarrierError,
    BarrierHeld,
    BarrierLockUnavailable,
    BarrierTimeout,
    FencedOut,
    FileSafetyError,
    MaintenanceActive,
)
from tools.recovery.fsutil import atomic_replace_private


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    c = FakeClock()
    monkeypatch.setattr(barrier_module, "_now", c)
    return c


def test_acquire_heartbeat_release_and_exclusion(tmp_path: Path, clock: FakeClock) -> None:
    state = tmp_path / "barrier"
    b = MaintenanceBarrier(state)
    lease = b.acquire(holder="coord-1", ttl_seconds=30, reason="backup")
    assert lease.epoch == 1
    assert stat.S_IMODE(os.lstat(state).st_mode) == 0o700
    assert stat.S_IMODE(os.lstat(b.lease_path).st_mode) == 0o600
    assert stat.S_IMODE(os.lstat(b.epoch_path).st_mode) == 0o600
    with pytest.raises(BarrierHeld):
        b.acquire(holder="coord-2", ttl_seconds=30, reason="backup")
    status = b.status()
    assert status["active"] is True
    assert status["epoch"] == 1
    assert "token" not in str(status).lower() or lease.token not in str(status)
    # heartbeat extends expiry only for matching token/epoch
    clock.advance(20)
    renewed = b.heartbeat(lease, ttl_seconds=30)
    assert renewed.expires_at > lease.expires_at
    stale = dataclasses.replace(lease, token="0" * 48)
    with pytest.raises(FencedOut):
        b.heartbeat(stale)
    with pytest.raises(FencedOut):
        b.release(stale)
    res = b.release(renewed)
    assert res["active"] is False
    with pytest.raises(FencedOut):
        b.release(renewed)
    lease2 = b.acquire(holder="coord-2", ttl_seconds=30, reason="second")
    assert lease2.epoch == 2
    # a new acquisition always increments epoch
    b.release(lease2)
    lease3 = b.acquire(holder="coord-3", ttl_seconds=30)
    assert lease3.epoch == 3


def test_expiry_takeover_fences_stale_lease(tmp_path: Path, clock: FakeClock) -> None:
    state = tmp_path / "barrier"
    b = MaintenanceBarrier(state)
    old = b.acquire(holder="coord-1", ttl_seconds=5, reason="backup")
    clock.advance(4)
    b.heartbeat(old)
    clock.advance(6)  # old lease expired
    status = b.status()
    assert status["active"] is False and status["expired"] is True
    new = b.acquire(holder="coord-2", ttl_seconds=30, reason="takeover")
    assert new.epoch == 2
    with pytest.raises(FencedOut):
        b.heartbeat(old)
    with pytest.raises(FencedOut):
        b.release(old)
    with pytest.raises(FencedOut):
        b.heartbeat(dataclasses.replace(new, epoch=1))


def test_participant_protocol_blocks_writes_and_requires_pause(tmp_path: Path, clock: FakeClock) -> None:
    state = tmp_path / "barrier"
    b = MaintenanceBarrier(state)
    participant = BarrierParticipant(b, "acquisition-1", role="writer", ttl_seconds=30)
    rec = participant.register()
    assert rec["state"] == "ACTIVE"
    participant.check_write()
    participant.check_read()
    lease = b.acquire(
        holder="coord-1",
        ttl_seconds=60,
        reason="coordinated backup",
        required_participants=("acquisition-1",),
        block_reads=True,
    )
    with pytest.raises(MaintenanceActive):
        participant.check_write()
    with pytest.raises(MaintenanceActive):
        participant.check_read()
    with pytest.raises(BarrierTimeout):
        b.wait_for_participants(lease, timeout=0.05, poll_interval=0.01)
    ack = participant.ack_pause(lease)
    assert ack["state"] == "PAUSED"
    assert ack["epoch"] == lease.epoch
    assert ack["barrier_token_sha256"] == lease.token_sha256()
    result = b.wait_for_participants(lease, timeout=1.0, poll_interval=0.01)
    assert result["acknowledged"] == ["acquisition-1"]
    # stale ack token cannot fulfill a later lease
    clock.advance(61)
    lease2 = b.acquire(holder="coord-1", ttl_seconds=60, required_participants=("acquisition-1",))
    assert lease2.epoch == lease.epoch + 1
    with pytest.raises(BarrierTimeout):
        b.wait_for_participants(lease2, timeout=0.05, poll_interval=0.01)
    # cannot resume while active
    with pytest.raises(MaintenanceActive):
        participant.resume()
    participant.ack_pause(lease2)
    b.release(lease2)
    rec = participant.resume()
    assert rec["state"] == "ACTIVE"
    participant.check_write()
    participant.check_read()


def test_participant_block_reads_flag(tmp_path: Path, clock: FakeClock) -> None:
    b = MaintenanceBarrier(tmp_path / "barrier")
    p = BarrierParticipant(b, "center-1", role="reader")
    p.register()
    lease = b.acquire(holder="coord", ttl_seconds=60, block_reads=False)
    with pytest.raises(MaintenanceActive):
        p.check_write()
    p.check_read()  # reads allowed when block_reads=False
    b.release(lease)
    p.check_write()


def test_epoch_regression_is_fenced(tmp_path: Path, clock: FakeClock) -> None:
    state = tmp_path / "barrier"
    b = MaintenanceBarrier(state)
    lease = b.acquire(holder="coord", ttl_seconds=60)
    b.release(lease)
    p = BarrierParticipant(b, "acquisition-2")
    p.register()
    assert p.last_epoch == 1
    atomic_replace_private(b.epoch_path, b"0\n", mode=0o600)
    with pytest.raises(FencedOut):
        p.check_write()
    with pytest.raises(FencedOut):
        p.heartbeat()


def test_advisory_mutex_gates_acquire_and_releases(tmp_path: Path) -> None:
    events: list[str] = []

    class FakeMutex:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        def __enter__(self):
            events.append("enter")
            if self.fail:
                raise BarrierLockUnavailable("held elsewhere")
            return self

        def __exit__(self, *exc):
            events.append("exit")

    state = tmp_path / "barrier-fail"
    b_fail = MaintenanceBarrier(state, advisory_mutex=FakeMutex(fail=True))
    with pytest.raises(BarrierLockUnavailable):
        b_fail.acquire(holder="coord", ttl_seconds=30)
    assert not (state / "lease.json").exists()
    assert not (state / "epoch").exists()
    assert events == ["enter"]

    events.clear()
    state2 = tmp_path / "barrier-ok"
    b_ok = MaintenanceBarrier(state2, advisory_mutex=FakeMutex(fail=False))
    lease = b_ok.acquire(holder="coord", ttl_seconds=30)
    assert events == ["enter", "exit"]
    b_ok.release(lease)


def test_barrier_state_file_safety(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    os.symlink(real, link)
    with pytest.raises(FileSafetyError):
        MaintenanceBarrier(link)
    b = MaintenanceBarrier(tmp_path / "barrier")
    lease = b.acquire(holder="coord", ttl_seconds=30)
    # corrupt lease JSON fails closed
    b.lease_path.write_text("{bad", encoding="utf-8")
    os.chmod(b.lease_path, 0o600)
    with pytest.raises(BarrierError):
        b.status()
    # symlinked lease path refused
    target = tmp_path / "else.json"
    target.write_text("{}", encoding="utf-8")
    os.chmod(target, 0o600)
    b.lease_path.unlink()
    os.symlink(target, b.lease_path)
    with pytest.raises(FileSafetyError):
        b.status()


def test_assert_snapshot_ready_requires_fresh_participant_ack_renewal_and_valid_lease(
    tmp_path: Path, clock: FakeClock
) -> None:
    state = tmp_path / "barrier-ready"
    b = MaintenanceBarrier(state)
    no_participant = b.acquire(holder="coord", ttl_seconds=60)
    with pytest.raises(BarrierError):
        b.assert_snapshot_ready(no_participant)
    check = b.assert_snapshot_ready(no_participant, require_participants=False)
    assert check["pause_ids"] == {}
    b.release(no_participant)
    p = BarrierParticipant(b, "acquisition-ready", role="writer", ttl_seconds=10)
    p.register()
    lease = b.acquire(
        holder="coord",
        ttl_seconds=60,
        reason="snapshot",
        required_participants=("acquisition-ready",),
    )
    with pytest.raises(BarrierError):
        b.assert_snapshot_ready(lease)
    ack = p.ack_pause(lease)
    first_pause = ack["pause_id"]
    assert len(first_pause) == 32 and first_pause != ""
    ready = b.assert_snapshot_ready(lease)
    assert ready["acknowledged"] == ["acquisition-ready"]
    assert ready["pause_ids"] == {"acquisition-ready": first_pause}
    clock.advance(5)
    renewed = p.heartbeat()
    assert renewed["pause_id"] == first_pause
    assert b.participant_status("acquisition-ready")["pause_id"] == first_pause
    intruder = BarrierParticipant(b, "acquisition-ready", role="writer", ttl_seconds=10)
    with pytest.raises(FencedOut):
        intruder.heartbeat()
    persisted = b.participant_status("acquisition-ready")
    assert persisted["pause_id"] == first_pause
    second_ack = p.ack_pause(lease)
    second_pause = second_ack["pause_id"]
    assert second_pause != first_pause
    with pytest.raises(BarrierError):
        b.assert_snapshot_ready(lease, expected_pause_ids={"acquisition-ready": first_pause})
    ready2 = b.assert_snapshot_ready(lease, expected_pause_ids={"acquisition-ready": second_pause})
    assert ready2["pause_ids"] == {"acquisition-ready": second_pause}
    clock.advance(11)
    with pytest.raises(BarrierError):
        b.assert_snapshot_ready(lease)
    with pytest.raises(FencedOut):
        p.heartbeat()
    expired = b.participant_status("acquisition-ready")
    assert expired["pause_id"] == second_pause and expired["expires_at"] == second_ack["expires_at"]
    third_ack = p.ack_pause(lease)
    third_pause = third_ack["pause_id"]
    assert third_pause != second_pause
    with pytest.raises(BarrierError):
        b.assert_snapshot_ready(lease, expected_pause_ids={"acquisition-ready": second_pause})
    ready3 = b.assert_snapshot_ready(lease, expected_pause_ids={"acquisition-ready": third_pause})
    assert ready3["pause_ids"] == {"acquisition-ready": third_pause}
    fake_lease = dataclasses.replace(lease, required_participants=())
    from_disk = b.assert_snapshot_ready(fake_lease, require_participants=False)
    assert from_disk["acknowledged"] == ["acquisition-ready"]
    assert from_disk["pause_ids"] == {"acquisition-ready": third_pause}
    clock.advance(61)
    with pytest.raises(FencedOut):
        b.assert_snapshot_ready(lease)
    b2 = MaintenanceBarrier(state)
    lease2 = b2.acquire(
        holder="coord-2",
        ttl_seconds=60,
        reason="takeover",
        required_participants=("acquisition-ready",),
    )
    with pytest.raises(FencedOut):
        b.assert_snapshot_ready(lease)
    with pytest.raises(BarrierError):
        b2.assert_snapshot_ready(lease2)
    p.ack_pause(lease2)
    assert b2.assert_snapshot_ready(lease2)["acknowledged"] == ["acquisition-ready"]
    b2.release(lease2)
    with pytest.raises(FencedOut):
        b2.assert_snapshot_ready(lease2)
