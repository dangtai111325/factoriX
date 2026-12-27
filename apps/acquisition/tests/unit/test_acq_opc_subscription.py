"""Monitored changes, Publish liveness and verified resampling are independent."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
import time
from types import SimpleNamespace

import pytest
from asyncua import Server, ua

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.opcua import OpcUaConnector
from factorix_acquisition.jobs import JobRunner, build_specs


SOURCE = "2025-06-06T00:00:00.000Z"
ARRIVAL = "2025-06-06T00:00:01.000Z"
VALUE = "ns=2;i=3"


class Host:
    def __init__(self):
        self.out = asyncio.Queue()
        self.success = []

    async def emit(self, spec, samples):
        self.out.put_nowait(samples)
        return len(samples)

    def record_ok(self, *args, **kwargs):
        self.success.append(args)

    async def receive(self):
        return await asyncio.wait_for(self.out.get(), 3.0)


def _runner(host, ids=(VALUE,), interval_ms=50):
    spec = build_specs({
        "connections": [{"id": "c", "protocol": "opcua"}],
        "jobs": [{"id": "j", "mode": "SUBSCRIBE", "connection_id": "c", "timeout_ms": 200}],
        "source_fields": [
            {"id": f"f{i}", "acquisition_job_id": "j", "address": {"node_id": node}}
            for i, node in enumerate(ids)
        ],
        "signal_bindings": [{"source_field_id": f"f{i}"} for i in range(len(ids))],
    })["j"]
    return JobRunner(replace(spec, interval_ms=interval_ms), host)


class SubscriptionFixture:
    def __init__(self):
        self.connected = True
        self.generation = 1
        self.sub = SimpleNamespace(last_publish_at=None)
        self.reads = []
        self.ready = asyncio.Event()
        self.reading = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.removed = False
        self.refused = []

    async def ensure_connected(self):
        pass

    async def subscribe(self, nodes, callback, *, period_ms):
        self.callback = callback
        self.ready.set()
        return self.sub, self.refused

    def change(self, value, node=VALUE):
        self.keepalive()
        self.callback(node, {
            "value": value, "quality": "GOOD", "source_time": SOURCE, "received_time": ARRIVAL,
        })

    def keepalive(self):
        self.sub.last_publish_at = time.monotonic()

    async def unsubscribe(self, sub):
        assert sub is self.sub
        self.removed = True

    async def read_values(self, nodes):
        self.reads.append(nodes)
        self.reading.set()
        await self.release.wait()
        return [{"node_id": node, "value": 7, "quality": "GOOD", "source_time": SOURCE} for node in nodes]


@asynccontextmanager
async def _run(fake, host, ids=(VALUE,)):
    task = asyncio.create_task(_runner(host, ids)._consume_opc(fake))
    try:
        await asyncio.wait_for(fake.ready.wait(), 1.0)
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert fake.removed


@pytest.mark.asyncio
async def test_silent_subscription_never_refreshes_from_cache_even_if_connected():
    fake, host = SubscriptionFixture(), Host()
    async with _run(fake, host) as task:
        fake.change(7)
        first, = await host.receive()
        assert first.received_time == ARRIVAL and first.source_time == SOURCE
        await asyncio.sleep(0.16)
        assert host.out.empty() and len(host.success) == 1
        assert not fake.reads
        fake.sub.last_publish_at = time.monotonic() - 5.0
        with pytest.raises(ConnectorError, match="stopped publishing"):
            await asyncio.wait_for(task, 1)
        assert fake.connected and host.out.empty()


@pytest.mark.asyncio
async def test_quiet_item_requires_new_publish_and_real_read_with_same_source_timestamp():
    fake, host = SubscriptionFixture(), Host()
    async with _run(fake, host):
        fake.change(7)
        await host.receive()
        await asyncio.sleep(0.12)
        fake.keepalive()
        value, = await host.receive()
        assert value.source_time == SOURCE and value.received_time != ARRIVAL and value.value == 7
        assert fake.reads == [[VALUE]]
        await asyncio.sleep(0.12)
        assert fake.reads == [[VALUE]] and host.out.empty()


@pytest.mark.asyncio
async def test_latest_callback_wins_over_delayed_read_and_coalesces_burst():
    fake, host = SubscriptionFixture(), Host()
    fake.release.clear()
    async with _run(fake, host):
        fake.keepalive()
        await asyncio.wait_for(fake.reading.wait(), 1)
        for value in range(1000):
            fake.change(value)
        fake.release.set()
        latest, = await host.receive()
        assert latest.value == 999 and latest.received_time == ARRIVAL
        assert host.out.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["new-generation", "disconnect"])
async def test_read_returned_after_session_lost_never_emits(lost):
    fake, host = SubscriptionFixture(), Host()
    fake.release.clear()
    async with _run(fake, host) as task:
        fake.keepalive()
        await asyncio.wait_for(fake.reading.wait(), 1)
        if lost == "new-generation":
            fake.generation += 1
        else:
            fake.connected = False
        fake.release.set()
        with pytest.raises(ConnectorError, match="session lost"):
            await asyncio.wait_for(task, 1)
        assert host.out.empty() and not host.success


@pytest.mark.asyncio
async def test_refused_item_never_falls_back_to_polling():
    fake, host = SubscriptionFixture(), Host()
    other = "ns=2;i=4"
    fake.refused = [other]
    async with _run(fake, host, [VALUE, other]):
        failure, = await host.receive()
        assert failure.field_id == "f1" and failure.reason == "OPC_MONITOR_FAILED"
        fake.keepalive()
        verified, = await host.receive()
        assert verified.field_id == "f0"
        assert fake.reads == [[VALUE]]


@pytest.mark.asyncio
async def test_loopback_monitored_static_value_receives_keepalive_and_verified_read(unused_tcp_port):
    endpoint = f"opc.tcp://127.0.0.1:{unused_tcp_port}/quiet/"
    allow = parse_allowlist([f"127.0.0.1:{unused_tcp_port}"])
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    index = await server.register_namespace("urn:fixture:quiet")
    node = await server.nodes.objects.add_variable(index, "Stable", 7.0)
    connector = OpcUaConnector(endpoint, allow)
    host = Host()
    runner = _runner(host, [node.nodeid.to_string()], interval_ms=200)
    async with server:
        task = asyncio.create_task(runner._consume_opc(connector))
        try:
            initial, = await host.receive()
            verified, = await host.receive()
            assert initial.value == verified.value == 7.0
            assert initial.source_time == verified.source_time
            assert verified.received_time > initial.received_time
            assert connector.connected
            # Simulate the instant a valid session's application certificate
            # expires while the server still publishes. No further successful
            # sample or callback may escape, even with the transport up.
            connector._identity = SimpleNamespace(expires=datetime.now(timezone.utc))
            await node.write_value(99.0)
            with pytest.raises(ConnectorError, match="session lost"):
                await asyncio.wait_for(task, 1)
            assert host.out.empty() and len(host.success) == 2
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await connector.close()


@pytest.mark.asyncio
async def test_refused_timestamp_does_not_mask_value_or_get_polled():
    fake, host = SubscriptionFixture(), Host()
    ts = "ns=2;i=10"
    fake.refused = [ts]
    runner = _runner(host)
    runner.spec.fields[0]["address"]["timestamp_node_id"] = ts
    task = asyncio.create_task(runner._consume_opc(fake))
    try:
        await asyncio.wait_for(fake.ready.wait(), 1.0)
        fake.change(12)
        initial, = await host.receive()
        assert initial.value == 12 and initial.reason == "SOURCE_TIME_UNAVAILABLE"
        await asyncio.sleep(0.12)
        fake.keepalive()
        verified, = await host.receive()
        assert verified.value == 7 and verified.reason == "SOURCE_TIME_UNAVAILABLE"
        assert fake.reads == [[VALUE]]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
