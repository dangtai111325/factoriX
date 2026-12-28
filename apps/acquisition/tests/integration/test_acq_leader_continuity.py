"""Session continuity with two acquisition workers against disposable PostgreSQL."""

import asyncio
import os
from urllib.parse import urlsplit
from types import SimpleNamespace
from uuid import uuid4

import pytest

from factorix_acquisition.config_provider import PgLeaderLock, to_asyncpg_dsn
from factorix_acquisition.jobs import build_specs
from factorix_acquisition.runtime import AcquisitionRuntime


def _test_dsn():
    if os.getenv("FACTORIX_ENVIRONMENT") != "test" or os.getenv("FACTORIX_ENABLE_DESTRUCTIVE_TESTS") != "YES_I_USE_EPHEMERAL_DB":
        pytest.skip("Requires an explicitly enabled ephemeral PostgreSQL fixture.")
    dsn = to_asyncpg_dsn(os.environ["FACTORIX_DATABASE_URL"])
    parsed = urlsplit(dsn)
    if parsed.hostname not in {"127.0.0.1", "localhost", "postgres-test"} or parsed.path != "/factorix_test":
        raise RuntimeError("Acquisition lock tests require the local factorix_test database.")
    return dsn


@pytest.mark.asyncio
@pytest.mark.parametrize("sign", [1, -1])
async def test_losing_exact_bigint_lock_requires_demotion_even_with_other_locks(sign):
    dsn = _test_dsn()
    key = sign * ((1 << 48) + (uuid4().int & 0xFFFFFFFF))
    first, second = PgLeaderLock(dsn, key), PgLeaderLock(dsn, key, takeover_delay_s=0)
    try:
        assert await first.probe() and await first.probe()
        assert not await second.probe()
        await first._conn.execute("SELECT pg_advisory_lock($1::bigint)", key + 1)
        assert await first._conn.fetchval("SELECT pg_advisory_unlock($1::bigint)", key)
        assert not await first.probe()
        assert await second.probe()
        assert not await first.probe()
    finally:
        await first.release()
        await second.release()


@pytest.mark.asyncio
async def test_active_standby_session_loss_stops_old_reader_and_allows_takeover():
    dsn = _test_dsn()
    key = uuid4().int & ((1 << 63) - 1)
    snapshot = {
        "connections": [{"id": "c", "protocol": "modbus_tcp"}],
        "jobs": [{"id": "j", "connection_id": "c"}],
        "source_fields": [{"id": "f", "acquisition_job_id": "j"}],
        "signal_bindings": [{"source_field_id": "f"}],
    }
    reads = [[], []]
    loop = asyncio.get_running_loop()

    def worker(index):
        runtime = AcquisitionRuntime(
            config_provider=None, control_plane=SimpleNamespace(finish_commissioning=None),
            publisher=SimpleNamespace(), leader_lock=PgLeaderLock(dsn, key), leader_probe_s=0.05,
        )
        runtime.snapshot = snapshot
        runtime.specs = build_specs(snapshot)

        async def read_loop(runner):
            while True:
                reads[index].append(loop.time())
                await asyncio.sleep(0.005)

        runtime._job_main = read_loop
        return runtime

    first, second = worker(0), worker(1)
    tasks = [asyncio.create_task(first._leader_loop())]
    try:
        async with asyncio.timeout(10):
            while len(reads[0]) < 3:
                await asyncio.sleep(0.01)
            tasks.append(asyncio.create_task(second._leader_loop()))
            while not second.leader_lock._observed_busy:
                await asyncio.sleep(0.005)
            assert not reads[1] and first._is_leader and not second._is_leader
            # Only tear down this fixture's own lock session, never an external backend.
            lost = loop.time()
            first.leader_lock.dsn = "postgresql://127.0.0.1:1/factorix_test"  # still isolated after session loss
            first.leader_lock._conn.terminate()
            while first.job_tasks or not reads[1]:
                await asyncio.sleep(0.01)
            old_count = len(reads[0])
            await asyncio.sleep(0.15)
            assert not first._is_leader and second._is_leader
            assert len(reads[0]) == old_count and len(reads[1]) > 3
            assert reads[0][-1] - lost < 0.25
            assert second.leader_lock.takeover_delay_s == 5
            assert reads[1][0] - lost >= 5
            assert reads[0][-1] < reads[1][0]
            print(f"Last old read after session loss: {reads[0][-1] - lost:.3f}s, takeover: {reads[1][0] - lost:.3f}s")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for runtime in (first, second):
            await runtime._demote()
            await runtime.leader_lock.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("loss", ["session", "lock"])
async def test_takeover_requires_uninterrupted_session_and_exact_lock(loss):
    dsn = _test_dsn()
    key = uuid4().int & ((1 << 62) - 1)
    first = PgLeaderLock(dsn, key)
    second = PgLeaderLock(dsn, key, takeover_delay_s=0.3)
    loop = asyncio.get_running_loop()
    candidate = None
    try:
        async with asyncio.timeout(5):
            assert await first.probe()
            assert not await second.probe()
            # Reconnect before competing. The standby must retain evidence
            # that the other worker held the lock.
            second._conn.terminate()
            await first.release()
            candidate = asyncio.create_task(second.probe())
            while not second._checking_takeover:
                await asyncio.sleep(0.005)
            assert not second.is_leader
            conn = second._conn
            if loss == "session":
                conn.terminate()
            else:
                # Lose just the target lock, preserving the live session
                # and another advisory lock on it until the check completes.
                await conn.execute("SELECT pg_advisory_lock($1::bigint)", key + 1)
                assert await conn.fetchval("SELECT pg_advisory_unlock($1::bigint)", key)
            assert not await candidate
            assert not second.is_leader
            started = loop.time()
            assert await second.probe()
            assert loop.time() - started >= second.takeover_delay_s
            if loss == "session":
                assert second._conn is not conn
            # Exactly one acquisition. Verifying ownership must never
            # recursively increment the session lock count.
            assert await second._conn.fetchval("SELECT pg_advisory_unlock($1::bigint)", key)
            assert not await second.probe()
    finally:
        if candidate is not None:
            candidate.cancel()
            await asyncio.gather(candidate, return_exceptions=True)
        await first.release()
        await second.release()


@pytest.mark.asyncio
async def test_always_guard_waits_for_first_grant_and_reconnect_but_not_ordinary_probes():
    lock = PgLeaderLock(_test_dsn(), uuid4().int & ((1 << 62) - 1), takeover_policy="always", takeover_delay_s=0.2)
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(5):
            for _ in range(2):
                started = loop.time()
                assert await lock.probe()
                assert loop.time() - started >= lock.takeover_delay_s
                conn = lock._conn
                assert await lock.probe() and lock._conn is conn
                conn.terminate()
                assert not await lock.probe()
    finally:
        await lock.release()
