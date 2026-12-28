"""WS-Q: leadership loss/regain restarts jobs (P0) and connection health is windowed, per job."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

import factorix_acquisition.config_provider as cp
from factorix_acquisition.connectors.errors import ConnectorError

from test_acq_runtime import FakeLeaderLock, GoodDevice, _runtime, _snapshot, _uid


async def _wait(predicate, timeout: float = 3.0) -> bool:  # noqa: ANN001
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


async def _stop(task: asyncio.Task[Any]) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# --------------------------------------------------------------------------- P0 leadership


@pytest.mark.asyncio
async def test_leadership_regain_restarts_jobs_with_unchanged_config(tmp_path: Path) -> None:
    """Demote (PG blip) -> re-promote with the SAME config revision: jobs must run again."""
    snap = _snapshot([{"name": "a"}, {"name": "b"}])
    lock = FakeLeaderLock(leader=True)
    runtime, broker, control = _runtime(
        {"snap": snap}, tmp_path, {_uid("conn", "a"): GoodDevice(), _uid("conn", "b"): GoodDevice()}, leader_lock=lock
    )
    task = asyncio.create_task(runtime.run())
    try:
        assert await _wait(lambda: len(runtime.job_tasks) == 2 and len(broker.observations) >= 2)
        lock.should_lead = False
        assert await _wait(lambda: not runtime._is_leader and runtime.job_tasks == {})
        assert runtime.conn_states == {} and runtime.job_health == {}
        before = len(broker.observations)

        lock.should_lead = True  # lock regained; config revision did not change
        assert await _wait(lambda: runtime._is_leader and len(runtime.job_tasks) == 2)
        assert all(not t.done() for t in runtime.job_tasks.values())
        assert await _wait(lambda: len(broker.observations) >= before + 4), "jobs must acquire again after re-promotion"
        assert runtime.leader_since is not None
        # The fresh evidence is reported as UP again (not a frozen pre-demotion state).
        assert await _wait(lambda: any(rep.get(_uid("conn", "a"), {}).get("state") == "UP" for rep in control.reports[-3:]))
        info = control.heartbeats[-1]["queues"]["runtime"]
        assert info["jobs_expected"] == 2 and info["jobs_running"] == 2
    finally:
        await _stop(task)


@pytest.mark.asyncio
async def test_lost_job_task_is_restarted_by_reconcile(tmp_path: Path) -> None:
    snap = _snapshot([{"name": "a"}])
    runtime, broker, _ = _runtime({"snap": snap}, tmp_path, {_uid("conn", "a"): GoodDevice()})
    await runtime.sync_config()
    job_id = _uid("job", "a")
    runtime.job_tasks[job_id].cancel()
    await asyncio.sleep(0.05)
    assert runtime.job_tasks[job_id].done()
    assert runtime.ensure_jobs_running() == 1
    assert not runtime.job_tasks[job_id].done()
    await runtime.close()


class _FakePgConn:
    def __init__(self, behaviour: dict[str, Any]) -> None:
        self.behaviour = behaviour
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed

    def add_termination_listener(self, callback) -> None:
        self.on_termination = callback

    async def fetchval(self, sql: str, *args: Any, timeout: float | None = None) -> Any:
        if self.behaviour.get("fail") or self.behaviour.pop("fail_once", False):
            self.closed = True
            raise ConnectionResetError("pg went away")
        if "pg_try_advisory_lock" in sql:
            return self.behaviour.get("grant", True)
        return True

    async def execute(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def close(self, timeout: float | None = None) -> None:
        self.closed = True

    def terminate(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_leader_lock_keeps_leadership_through_a_short_pg_blip(monkeypatch: pytest.MonkeyPatch) -> None:
    behaviour: dict[str, Any] = {"fail": False, "grant": True, "connect_fail": False}

    async def fake_connect(*args: Any, **kwargs: Any) -> _FakePgConn:
        if behaviour["connect_fail"]:
            raise OSError("connection refused")
        return _FakePgConn(behaviour)

    monkeypatch.setattr(cp.asyncpg, "connect", fake_connect)
    lock = cp.PgLeaderLock("postgresql://x/y", grace_probes=2)
    assert await lock.probe() is True and lock.is_leader

    # One broken session: re-opened and re-locked within the same probe -> no demotion at all.
    behaviour["fail_once"] = True
    assert await lock.probe() is True
    assert lock._failed_probes == 0

    # PostgreSQL unreachable: leadership kept for the grace probes, then demoted.
    behaviour.update(fail=True, connect_fail=True)
    assert await lock.probe() is True
    assert await lock.probe() is True
    assert await lock.probe() is False and not lock.is_leader

    # Back, but another instance holds the lock -> stays standby.
    behaviour.update(fail=False, connect_fail=False, grant=False)
    assert await lock.probe() is False


# --------------------------------------------------------------------------- windowed connection health


class FlakyDevice:
    """Every other read times out, the rest succeed: data keeps arriving."""

    def __init__(self) -> None:
        self.calls = 0

    async def read_raw(self, block):  # noqa: ANN001
        self.calls += 1
        if self.calls % 2 == 0:
            raise ConnectorError("TIMEOUT", "Modbus unit 1 did not answer within 3 s.")
        return [5] * block.count

    async def close(self) -> None:
        return None


class DeadDevice:
    async def read_raw(self, block):  # noqa: ANN001
        raise ConnectorError("NETWORK", "Cannot connect to Modbus TCP 127.0.0.1:502.")

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_intermittent_failures_while_data_arrives_never_report_down(tmp_path: Path) -> None:
    """Owner bug: the source keeps delivering but the system recorded 'lost connection'."""
    snap = _snapshot([{"name": "flaky", "interval_ms": 200}])
    cid = _uid("conn", "flaky")
    runtime, broker, control = _runtime({"snap": snap}, tmp_path, {cid: FlakyDevice()})
    runtime.min_degrade_s = 1.0
    task = asyncio.create_task(runtime.run())
    try:
        await asyncio.sleep(3.0)
    finally:
        await _stop(task)
    states = [rep[cid]["state"] for rep in control.reports if cid in rep]
    assert states and set(states) == {"UP"}, states
    good = [o for o in broker.observations if o.quality.value == "GOOD"]
    bad = [o for o in broker.observations if o.quality.value == "BAD"]
    assert good and not bad, "a transient failure must not emit BAD rows while reads keep succeeding"
    assert any(rep[cid].get("reads_failed", 0) > 0 for rep in control.reports if cid in rep)
    assert any("Intermittent" in (rep[cid].get("warning") or "") for rep in control.reports if cid in rep)


@pytest.mark.asyncio
async def test_sustained_failure_reports_down_after_the_window_only(tmp_path: Path) -> None:
    snap = _snapshot([{"name": "dead", "interval_ms": 200}])
    cid = _uid("conn", "dead")
    runtime, broker, control = _runtime({"snap": snap}, tmp_path, {cid: DeadDevice()})
    runtime.min_degrade_s = 1.5
    task = asyncio.create_task(runtime.run())
    started = time.monotonic()
    try:
        assert await _wait(lambda: any(rep.get(cid, {}).get("state") == "DOWN" for rep in control.reports), timeout=5.0)
        elapsed = time.monotonic() - started
        assert await _wait(lambda: any(o.quality.value == "BAD" for o in broker.observations), timeout=3.0)
        await asyncio.sleep(0.5)
    finally:
        await _stop(task)
    assert elapsed >= 1.4, "DOWN must not be reported before the degrade window"
    down = next(rep[cid] for rep in control.reports if rep.get(cid, {}).get("state") == "DOWN")
    assert down["last_error_code"] == "NETWORK"
    assert len([o for o in broker.observations if o.quality.value == "BAD"]) == 1


def _two_job_snapshot() -> dict[str, Any]:
    snap = _snapshot([{"name": "m1"}, {"name": "m2"}])
    # put job m2 on connection m1 (one gateway, two units)
    shared = _uid("conn", "m1")
    snap["jobs"][1]["connection_id"] = shared
    snap["connections"] = [c for c in snap["connections"] if c["id"] == shared]
    return snap


def test_connection_state_is_aggregated_per_job_not_last_writer_wins(tmp_path: Path) -> None:
    async def scenario() -> None:
        snap = _two_job_snapshot()
        runtime, _, _ = _runtime({"snap": snap}, tmp_path, {_uid("conn", "m1"): GoodDevice()})
        runtime.min_degrade_s = 1.0
        await runtime.apply_snapshot(snap, 1, "x", start_jobs=False)
        cid = _uid("conn", "m1")
        j1, j2 = _uid("job", "m1"), _uid("job", "m2")
        runtime.record_ok(cid, 5, 1, job_id=j1)
        runtime.record_ok(cid, 5, 1, job_id=j2)
        # job 2 fails last: old code reported the whole connection DOWN at this instant
        runtime.record_failure(cid, ConnectorError("TIMEOUT", "late"), job_id=j2)
        assert runtime.connection_report()[cid]["state"] == "UP"
        # job 2 keeps failing for longer than the window while job 1 keeps reading
        runtime.job_health[j2].last_ok_mono = time.monotonic() - 5.0
        runtime.record_failure(cid, ConnectorError("TIMEOUT", "late"), job_id=j2)
        runtime.record_ok(cid, 5, 1, job_id=j1)
        report = runtime.connection_report()[cid]
        assert report["state"] == "DOWN" and report["jobs_failing"] == 1 and report["jobs_total"] == 2
        assert report["last_error"].startswith("1 of 2 jobs failing")
        await runtime.close()

    asyncio.run(scenario())


class _Transport:
    def __init__(self) -> None:
        self.state = "UP"
        self.down_since: float | None = None
        self.last_error_code: str | None = None
        self.last_error: str | None = None
        self.last_message_at: str | None = None

    async def close(self) -> None:
        return None


def test_push_transport_blip_shorter_than_window_is_not_reported(tmp_path: Path) -> None:
    async def scenario() -> None:
        snap = _snapshot([{"name": "mq", "protocol": "mqtt", "config": {"host": "127.0.0.1", "port": 1883}, "address": {"topic": "t", "jsonpath": "$.v"}}])
        runtime, _, _ = _runtime({"snap": snap}, tmp_path, {})
        runtime.min_degrade_s = 2.0
        await runtime.apply_snapshot(snap, 1, "x", start_jobs=False)
        cid, jid = _uid("conn", "mq"), _uid("job", "mq")
        transport = _Transport()
        runtime.connectors[cid] = ("fp", transport)
        runtime.record_ok(cid, None, 3, job_id=jid)
        transport.state, transport.down_since = "DOWN", time.monotonic()
        transport.last_error_code, transport.last_error = "NETWORK", "MQTT connection lost (keepalive)."
        assert runtime.connection_report()[cid]["state"] == "UP"  # 1 s reconnect window: not an outage
        transport.down_since = time.monotonic() - 3.0
        assert runtime.connection_report()[cid]["state"] == "DOWN"
        # connected but silent publisher -> SILENT (distinct from a connector error)
        transport.state, transport.down_since = "UP", None
        runtime.job_health[jid].last_ok_mono = time.monotonic() - 10.0
        report = runtime.connection_report()[cid]
        assert report["state"] == "SILENT" and report["last_error_code"] == "NO_DATA"
        runtime.connectors.clear()
        await runtime.close()

    asyncio.run(scenario())


def test_runtime_info_lists_running_connections(tmp_path: Path) -> None:
    async def scenario() -> None:
        snap = _snapshot([{"name": "a"}])
        runtime, _, _ = _runtime({"snap": snap}, tmp_path, {_uid("conn", "a"): GoodDevice()})
        await runtime.sync_config()
        info = runtime.runtime_info()
        assert info["connections_running"] == [_uid("conn", "a")]
        assert info["started_at"] and info["leader_since"] is None  # no leader lock in this fixture: run() sets it
        await runtime.close()

    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_default_lock_stops_at_first_failed_probe_and_never_reconnects_before_demotion(monkeypatch):
    behaviour = {"grant": True}
    connections = []

    async def connect(*args, **kwargs):
        conn = _FakePgConn(behaviour)
        connections.append(conn)
        return conn

    monkeypatch.setattr(cp.asyncpg, "connect", connect)
    lock = cp.PgLeaderLock("postgresql://x/y")
    try:
        assert await lock.probe()
        behaviour["fail_once"] = True
        assert not await lock.probe()
        assert lock.waiting_for_database and not lock.is_leader and len(connections) == 1
        assert await lock.probe() and not lock.waiting_for_database
        connections[-1].closed = True
        assert not await lock.probe() and len(connections) == 2
        behaviour["grant"] = False
        assert not await lock.probe() and not lock.waiting_for_database
    finally:
        await lock.release()


@pytest.mark.asyncio
async def test_cold_start_waits_for_lock_even_with_valid_lkg(tmp_path: Path, monkeypatch):
    import json

    async def offline(*args, **kwargs):
        raise OSError("database unavailable")

    monkeypatch.setattr(cp.asyncpg, "connect", offline)
    snap = _snapshot([{"name": "a"}])
    lock = cp.PgLeaderLock("postgresql://x/y")
    runtime, broker, control = _runtime({"snap": snap}, tmp_path, {}, leader_lock=lock)
    runtime.health_path = tmp_path / "health.json"
    runtime.config_provider.lkg.save(snap, 1, cp.checksum(snap))
    task = asyncio.create_task(runtime.run())
    try:
        assert await _wait(lambda: runtime.health_path.exists())
        status = json.loads(runtime.health_path.read_text())
        assert status["leader_state"] == "WAITING_FOR_DATABASE" and not status["ok"]
        assert not runtime._is_leader and not runtime.job_tasks
        assert runtime.snapshot is None and not broker.observations and not control.heartbeats
    finally:
        await _stop(task)


@pytest.mark.asyncio
async def test_demotion_cancels_all_readers_before_waiting_for_slow_cleanup(tmp_path: Path):
    runtime, _, _ = _runtime({"snap": _snapshot([])}, tmp_path, {})
    closing, second_cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def read(first):
        try:
            await asyncio.Event().wait()
        finally:
            if first:
                closing.set()
                await release.wait()
            else:
                second_cancelled.set()

    runtime.job_tasks = {"first": asyncio.create_task(read(True)), "second": asyncio.create_task(read(False))}
    await asyncio.sleep(0)
    task = asyncio.create_task(runtime._demote())
    try:
        await asyncio.wait_for(closing.wait(), 1)
        await asyncio.wait_for(second_cancelled.wait(), 1)
        assert not runtime._is_leader and not task.done()
    finally:
        release.set()
        await task
        await runtime.close()


@pytest.mark.asyncio
async def test_commissioning_claim_returned_after_demotion_never_starts_io(tmp_path: Path, monkeypatch):
    runtime, _, control = _runtime({"snap": _snapshot([])}, tmp_path, {})

    async def late(**kwargs):
        await runtime._demote()
        await runtime._promote()
        return [{"id": "stale"}]

    monkeypatch.setattr(control, "claim_commissioning_jobs", late)
    try:
        assert await runtime.poll_commissioning_once() == 0
        assert not runtime._commands
    finally:
        await runtime.close()


@pytest.mark.parametrize("raw,expected", [
    (None, 5), ("0", 0), ("11", 11), ("60", 60),
    ("-1", 5), ("61", 5), ("3.5", 5), ("invalid", 5),
])
def test_takeover_delay_is_an_acquisition_only_setting(monkeypatch, raw, expected):
    from factorix_acquisition.__main__ import _takeover_delay_s

    key = "FACTORIX_ACQUISITION_TAKEOVER_DELAY_S"
    if raw is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, raw)
    assert _takeover_delay_s() == expected


@pytest.mark.asyncio
async def test_database_outage_only_does_not_delay_an_uncontested_cold_start(monkeypatch):
    attempts = 0

    async def connect(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("offline")
        return _FakePgConn({"grant": True})

    monkeypatch.setattr(cp.asyncpg, "connect", connect)
    lock = cp.PgLeaderLock("postgresql://x/y", takeover_delay_s=60)
    try:
        assert not await lock.probe() and lock.waiting_for_database
        assert await asyncio.wait_for(lock.probe(), timeout=1)
        assert await asyncio.wait_for(lock.probe(), timeout=1)
        assert not lock.waiting_for_database
    finally:
        await lock.release()


@pytest.mark.asyncio
async def test_cancelled_takeover_discards_candidate_session_and_keeps_contention(monkeypatch):
    behaviour = {"grant": False}
    sessions = []

    async def connect(*args, **kwargs):
        conn = _FakePgConn(behaviour)
        sessions.append(conn)
        return conn

    monkeypatch.setattr(cp.asyncpg, "connect", connect)
    lock = cp.PgLeaderLock("postgresql://x/y", takeover_delay_s=60)
    try:
        assert not await lock.probe()
        behaviour["grant"] = True
        for _ in range(2):
            task = asyncio.create_task(lock.probe())
            try:
                assert await _wait(lambda: lock._checking_takeover, timeout=1)
                assert not lock.is_leader and not task.done()
            finally:
                await _stop(task)
            assert sessions[-1].closed and not lock.is_leader
        assert len(sessions) == 2
    finally:
        await lock.release()


@pytest.mark.parametrize("options", [
    {"takeover_policy": "invalid"},
    {"takeover_policy": "always", "takeover_delay_s": 0},
    {"takeover_policy": "always", "grace_probes": 1},
])
def test_unsafe_ha_settings_are_rejected(options):
    with pytest.raises(ValueError):
        cp.PgLeaderLock("postgresql://x/y", **options)


@pytest.mark.parametrize("policy,delay,expected,seconds", [
    (None, None, "always", 5),
    (None, "9", "always", 9),
    (None, "invalid", "always", 5),
    (None, "0", "contended", 0),
    (" COnTended ", None, "contended", 5),
    ("ALWAYS", "8", "always", 8),
])
def test_runtime_guards_first_grant_unless_operator_opts_out(monkeypatch, policy, delay, expected, seconds):
    from factorix_acquisition.__main__ import _runtime_leader_lock

    for suffix, value in (("POLICY", policy), ("DELAY_S", delay)):
        key = "FACTORIX_ACQUISITION_TAKEOVER_" + suffix
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    lock = _runtime_leader_lock("postgresql://example.invalid/fixture", 7)
    assert (lock.takeover_policy, lock.takeover_delay_s, lock.lock_key) == (expected, seconds, 7)


@pytest.mark.parametrize("policy", ["always", "bad-policy"])
def test_runtime_never_silently_downgrades_an_explicit_policy(monkeypatch, policy):
    from factorix_acquisition.__main__ import _runtime_leader_lock

    monkeypatch.setenv("FACTORIX_ACQUISITION_TAKEOVER_POLICY", policy)
    monkeypatch.setenv("FACTORIX_ACQUISITION_TAKEOVER_DELAY_S", "0")
    with pytest.raises(ValueError):
        _runtime_leader_lock("postgresql://example.invalid/fixture", 7)
