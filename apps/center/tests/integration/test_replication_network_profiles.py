"""Opt-in bounded two-Edge live replication transport measurements on disposable PG17."""
from __future__ import annotations

import asyncio
import ctypes
import json
import math
import os
import re
import socket
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from apps.center.tests.integration import test_live_wss_tls_pg_e2e as live
from apps.center.tests.integration import test_live_wss_two_edge_scope_e2e as two
from apps.center.tests.integration.conftest import assert_isolated_test_environment
from apps.center.tests.integration.test_edge_review_integration import _ensure_center_test_db
from factorix.application.installation.tls_identity import ensure_tls_identity
from factorix.application.replication.catalog_export import canonical_hash
from factorix.platform.db import to_asyncpg_dsn
from factorix.platform.security import new_token


class SocketInstruction(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]


class SocketProgram(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(SocketInstruction))]


def set_packet_loss(sock, percent):
    """Linux socket filter on this relay socket only. Kernel TCP performs retransmission."""
    assert percent in (0, 1, 3)
    # UAPI linux/filter.h: load random uint32, modulo 100, drop if below threshold.
    rules = (SocketInstruction * 5)((0x20, 0, 0, (-4096 + 56) & 0xffffffff),
                                    (0x94, 0, 0, 100), (0x35, 1, 0, percent),
                                    (0x06, 0, 0, 0), (0x06, 0, 0, 0xffffffff))
    program = SocketProgram(len(rules), rules)
    sock.setsockopt(socket.SOL_SOCKET, 26, bytes(program))  # SO_ATTACH_FILTER


def tcp_retransmissions():
    lines = [row.split()[1:] for row in Path("/proc/net/snmp").read_text().splitlines() if row.startswith("Tcp:")]
    return int(dict(zip(*lines, strict=True))["RetransSegs"])


def process_resources():
    result = {"workers": 0, "fds": 0, "threads": 0, "relay_tasks": len(asyncio.all_tasks())}
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            command = (proc / "cmdline").read_bytes().split(b"\x00")
            if b"-c" not in command:
                continue
            code = command[command.index(b"-c") + 1]
            if b"EDGE_LIVE_READY" in code or b"CENTER_LIVE_READY" in code:
                result["workers"] += 1
                result["fds"] += len(list((proc / "fd").iterdir()))
                result["threads"] += len(list((proc / "task").iterdir()))
        except FileNotFoundError:
            continue
    assert result["workers"] == 3
    return result


class Relay:
    """Full-duplex ciphertext relay. Models delay, serialization and disconnects only."""

    def __init__(self, upstream_port=8443):
        self.upstream_port = upstream_port
        self.delay = 0.0
        self.bps = 0
        self.share_bandwidth = False
        self.wire_free = [0.0, 0.0]
        self.online = True
        self.bytes = [0, 0]
        self.accepted = 0
        self.sessions = set()
        self.sockets = set()
        self.loss = 0

    def packet_loss(self, percent):
        self.loss = percent
        for sock in self.sockets:
            set_packet_loss(sock, percent)

    async def pipe(self, reader, writer, direction):
        wire_free = monotonic()
        queued = asyncio.Queue(maxsize=8)

        async def receive():
            nonlocal wire_free
            while chunk := await reader.read(8192):
                wire_free = max(monotonic(), wire_free)
                if self.bps:
                    if self.share_bandwidth:
                        wire_free = max(wire_free, self.wire_free[direction])
                    wire_free += len(chunk) * 8 / self.bps
                    if self.share_bandwidth:
                        self.wire_free[direction] = wire_free
                await queued.put((wire_free + self.delay, chunk))
            await queued.put(None)

        async def forward():
            while item := await queued.get():
                due, chunk = item
                await asyncio.sleep(max(0.0, due - monotonic()))
                writer.write(chunk)
                await writer.drain()
                self.bytes[direction] += len(chunk)

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(receive())
            tasks.create_task(forward())

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.sessions.add(task)
        task.add_done_callback(self.sessions.discard)
        state = None
        transfers = []
        try:
            if not self.online:
                return
            upstream, state = await asyncio.open_connection("127.0.0.1", self.upstream_port)
            for endpoint in (writer, state):
                sock = endpoint.get_extra_info("socket")
                if self.loss:
                    set_packet_loss(sock, self.loss)
                self.sockets.add(sock)
            self.accepted += 1
            transfers = [asyncio.create_task(self.pipe(reader, state, 0)),
                         asyncio.create_task(self.pipe(upstream, writer, 1))]
            await asyncio.wait(transfers, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for transfer in transfers:
                transfer.cancel()
            await asyncio.gather(*transfers, return_exceptions=True)
            for endpoint in (writer, state):
                if endpoint is not None:
                    self.sockets.discard(endpoint.get_extra_info("socket"))
                    endpoint.close()
                    with suppress(OSError, TimeoutError):
                        await asyncio.wait_for(endpoint.wait_closed(), 2)
            self.sessions.discard(task)

    async def disconnect(self):
        self.online = False
        while tasks := tuple(self.sessions):
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.sessions.difference_update(tasks)


async def calibrate_link(rtt, mbps):
    """Check delivery rate with a known payload before measuring the real (smaller) WSS stream."""
    payload = bytes(range(256)) * (2048 if mbps else 1)

    async def consume(reader, writer):
        try:
            assert await reader.readexactly(len(payload)) == payload
            writer.write(b"ok")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(consume, "127.0.0.1", 0) as sink:
        relay = Relay(sink.sockets[0].getsockname()[1])
        relay.bps = mbps * 1_000_000
        relay.delay = rtt / 2000
        async with await asyncio.start_server(relay.handle, "127.0.0.1", 0) as gateway:
            reader, writer = await asyncio.open_connection("127.0.0.1", gateway.sockets[0].getsockname()[1])
            try:
                started = monotonic()
                writer.write(payload)
                await writer.drain()
                assert await asyncio.wait_for(reader.readexactly(2), 15) == b"ok"
                elapsed = monotonic() - started
                observed = 8 * len(payload) / elapsed / 1_000_000
                if not mbps:
                    assert elapsed * 1000 >= rtt - 1
                    return {"probe_bytes": len(payload), "roundtrip_ms": round(elapsed * 1000, 2)}
                assert 0.70 * mbps <= observed <= 1.05 * mbps
                return {"bytes": len(payload), "seconds": round(elapsed, 3), "measured_mbps": round(observed, 3)}
            finally:
                writer.close()
                await writer.wait_closed()
                await relay.disconnect()


@asynccontextmanager
async def installation(tmp_path, monkeypatch, relay, *, with_history=False, worker_factory=two._edge_worker):
    url = os.environ["FACTORIX_DATABASE_URL"]
    assert_isolated_test_environment()
    assert make_url(url).host == "postgres-test" and make_url(url).database == "factorix_test"
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    # The real machine listener exclusively accepts direct WSS on port 8443.
    # The ciphertext relay runs in front on a separately configured fixture endpoint.
    monkeypatch.setattr(two, "LIVE_ENDPOINT", "https://127.0.0.1:18443")
    history_digest = canonical_hash({"default_mode": "FULL_HISTORY", "rules": []}) if with_history else None
    ids = two._ids()
    center = ids["center"]
    cert, key, pin = ensure_tls_identity(tmp_path / "network-test", installation_id=str(center["inst"]))
    async with AsyncExitStack() as stack:
        center_url = await _ensure_center_test_db(url)
        second_url, second_db = await two._create_edge_b_db(url)
        stack.push_async_callback(two._drop_edge_b_db, url, second_db)

        async def pool(db_url):
            result = await asyncpg.create_pool(to_asyncpg_dsn(db_url), min_size=1, max_size=3)
            stack.push_async_callback(result.close)
            return result

        receiver = await pool(center_url)
        nodes = {}
        for label, db_url in (("a", url), ("b", second_url)):
            node = ids[label]
            node["token"] = new_token()
            db = await pool(db_url)
            previous = await two._prev_profile(db)
            stack.push_async_callback(two._cleanup_edge, db, node, previous)
            await two._seed_edge(db, node, fingerprint=pin, raw_token=node["token"],
                                 center_inst=center["inst"], center_tid=center["tid"],
                                 base_time=datetime.now(timezone.utc) - timedelta(seconds=5),
                                 values={"temp": 1.0, "aux": 5.0})
            if with_history:
                await db.execute("UPDATE sync_policies SET default_mode='FULL_HISTORY', policy_hash=$2 WHERE tenant_id=$1",
                                 node["tid"], history_digest)
            nodes[label] = (node, db, db_url)
        previous = await two._prev_profile(receiver)
        stack.push_async_callback(two._cleanup_center, receiver, center["tid"], previous)
        await two._seed_center(receiver, ids, fingerprint=pin)
        if with_history:
            await receiver.execute("UPDATE sync_policies SET default_mode='FULL_HISTORY', policy_hash=$2 WHERE tenant_id=$1",
                                   center["tid"], history_digest)
        await stack.enter_async_context(live._center_live_server(cert=cert, key=key, center_url=center_url, tmp_path=tmp_path))
        server = await asyncio.start_server(relay.handle, "127.0.0.1", 18443)
        await stack.enter_async_context(server)
        stack.push_async_callback(relay.disconnect)
        edges = {}
        worker_script = two._EDGE_WORKER_SCRIPT
        for label, (node, db, db_url) in nodes.items():
            diagnostic = ("import logging\n"
                          f"logging.getLogger('factorix.application.replication.live_sender').addHandler("
                          f"logging.FileHandler({str(tmp_path / ('edge-' + label + '.log'))!r}))\n")
            monkeypatch.setattr(two, "_EDGE_WORKER_SCRIPT", diagnostic + worker_script)
            send = await stack.enter_async_context(worker_factory(db_url, label))
            edges[label] = (node, db, send, center["by_edge"][label]["signals"]["temp"])
        initial = {values[3]: {"event_uid": f"{label}-temp-snapshot"} for label, values in edges.items()}
        try:
            await live._wait_until(lambda: two._rows_ready(receiver, center["tid"], initial),
                                   timeout=35, failure="Initial two-origin WSS snapshots")
        except AssertionError as exc:
            rows = await receiver.fetchval("SELECT count(*) FROM replica_latest WHERE tenant_id=$1", center["tid"])
            reasons = set()
            for logfile in tmp_path.glob("edge-*.log"):
                for message in logfile.read_text().splitlines():
                    reasons.update(re.findall(r"\b[A-Z][A-Z_]{3,60}\b", message))
            raise AssertionError(f"Initial WSS rows={rows}, relay_connections={relay.accepted}, "
                                 f"relay_bytes={relay.bytes}, sender_codes={sorted(reasons)}") from exc
        yield edges, receiver, center["tid"]


@pytest.mark.asyncio
async def test_two_edge_impaired_wss(tmp_path, monkeypatch):
    mode = os.environ.get("FACTORIX_M_NETWORK_PROFILE")
    if mode not in {"profiles", "long-outage"}:
        pytest.skip("requires explicit isolated transport profile")
    relay = Relay()
    async with installation(tmp_path, monkeypatch, relay) as (edges, center, tid):
        seq = 1

        async def commit(label):
            node, db, send, mapped = edges[label]
            uid = f"{label}-network-{seq}"
            now = datetime.now(timezone.utc)
            await two._commit_latest(db, node, "temp", value=float(seq), seq=seq, event_uid=uid,
                                     observation_id=uuid4(), source=now, acquired=now, received=now)
            started = monotonic()
            await two._send_dirty(send, node, "temp")
            return started, {mapped: {"event_uid": uid, "source_sequence": seq, "origin_installation_id": node["inst"], "source_time": now}}

        async def applied(item, timeout=35):
            started, expected = item
            await live._wait_until(lambda: two._rows_ready(center, tid, expected),
                                   timeout=timeout, failure="Missing committed origin-specific sequence")
            observed_at = datetime.now(timezone.utc)
            age = (observed_at - next(iter(expected.values()))["source_time"]).total_seconds()
            return round((monotonic() - started) * 1000, 1), round(age * 1000, 1)

        def evidence(**fields):
            print("M_NETWORK " + json.dumps(fields, sort_keys=True), flush=True)

        if mode == "profiles":
            for rtt, mbps in ((0, 0), (50, 0), (100, 0), (200, 0), (0, 5), (0, 1)):
                calibration = await calibrate_link(rtt, mbps)
                relay.delay, relay.bps = rtt / 2000, mbps * 1_000_000
                samples = {label: [] for label in edges}
                before = list(relay.bytes)
                start = monotonic()
                age_samples = {label: [] for label in edges}
                for step in range(22):
                    seq += 1
                    pending = await asyncio.gather(*(commit(label) for label in edges))
                    observed = await asyncio.gather(*(applied(item) for item in pending))
                    if step >= 2:
                        for label, (value, age) in zip(edges, observed, strict=True):
                            samples[label].append(value)
                            age_samples[label].append(age)

                def percentiles(by_origin):
                    return {label: {f"p{p}": sorted(values)[math.ceil(len(values) * p / 100) - 1]
                                    for p in (50, 95, 99)} for label, values in by_origin.items()}

                evidence(rtt_ms=rtt, mbps_per_direction_per_connection=mbps, samples_per_origin=20,
                         duration_s=round(monotonic() - start, 2), link_calibration=calibration, commit_to_center_ms=percentiles(samples),
                         source_age_ms=percentiles(age_samples), warmup_per_origin=2,
                         tls_payload_bytes=[n - old for n, old in zip(relay.bytes, before, strict=True)])
            relay.delay, relay.bps = 0, 0
            for probability in (1, 3):
                relay.packet_loss(probability)
                for cadence in (5, 1):
                    base = monotonic()
                    reopens = relay.accepted
                    retrans = tcp_retransmissions()
                    observed = []
                    for n in range(5 if cadence == 5 else 20):
                        await asyncio.sleep(max(0, base + n * cadence - monotonic()))
                        seq += 1
                        pending = await asyncio.gather(*(commit(label) for label in edges))
                        observed.extend(await asyncio.gather(*(applied(item) for item in pending)))
                    evidence(loss_probability_pct=probability, cadence_s=cadence,
                             events_verified=len(observed), max_commit_ms=max(v[0] for v in observed),
                             kernel_retransmissions=tcp_retransmissions() - retrans,
                             reconnects=relay.accepted - reopens)
            relay.packet_loss(0)
        relay.delay, relay.bps = 0, 0
        outages = [(30, 0)] + [(15, 30)] * 5 if mode == "profiles" else [(600, 0), (3600, 0)]
        for cycle, (offline, recover) in enumerate(outages, 1):
            before = {}
            for label, (_, _, _, mapped) in edges.items():
                row = await two._center_row(center, tid, mapped)
                before[mapped] = {"event_uid": row["event_uid"], "source_sequence": row["source_sequence"]}
            await relay.disconnect()
            start = monotonic()
            local_commits = 0
            for tick in range(0, offline, 60):
                await asyncio.sleep(max(0, start + tick - monotonic()))
                seq += 1
                pending = await asyncio.gather(*(commit(label) for label in edges))
                for node, db, _, _ in edges.values():
                    current = await db.fetchval(
                        "SELECT source_sequence FROM latest_signal_state WHERE tenant_id=$1 AND signal_id=$2",
                        node["tid"], node["signals"]["temp"])
                    assert current == seq
                local_commits += 1
                assert await two._rows_ready(center, tid, before)
                if tick and tick % 300 == 0:
                    evidence(outage_in_progress_s=tick, planned_s=offline, commits_per_origin=local_commits)
            await asyncio.sleep(max(0, offline - (monotonic() - start)))
            assert await two._rows_ready(center, tid, before)
            relay.online = True
            resumed = monotonic()
            await asyncio.gather(*(applied(item, timeout=55) for item in pending))
            elapsed = monotonic() - resumed
            assert len(relay.sessions) == 2
            await asyncio.sleep(max(0, recover - elapsed))
            assert len(relay.sessions) == 2
            evidence(cycle=cycle, offline_s=round(resumed-start, 2),
                     recovery_ms=round(elapsed*1000, 1), observation_s=recover, commits_per_origin=local_commits,
                     active_sessions=len(relay.sessions), accepted_sessions=relay.accepted, resources=process_resources())
