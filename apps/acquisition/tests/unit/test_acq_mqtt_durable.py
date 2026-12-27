"""MQTT durable event admission and packet-level ACK ordering."""

import asyncio
from unittest.mock import MagicMock

from paho.mqtt.client import MQTTMessage
import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.mqtt import MqttConnector
from factorix_acquisition.jobs import MqttRoutes, build_specs
from test_acq_runtime import _runtime, _snapshot


def _event_snapshot():
    config = {"host": "127.0.0.1", "clean_session": False, "qos": 1}
    source = _snapshot([{"name": name, "protocol": "mqtt", "config": config} for name in ("a", "b", "c")])
    for i, job in enumerate(source["jobs"]):
        job["connection_id"] = source["connections"][0]["id"]
        source["source_fields"][i]["address_json"] = {
            "topic": "plant/event" if i != 1 else "plant/+", "jsonpath": "$.reading",
            "delivery_policy": "ALL_EVENTS" if i < 2 else "LATEST_ONLY",
        }
    return source


def _packet():
    msg = MQTTMessage(mid=31, topic=b"plant/event")
    msg.payload = b'{"reading":7}'
    msg.dup = True
    msg.qos = 1
    return msg


async def _setup(tmp_path):
    snap = _event_snapshot()
    runtime, _, _ = _runtime({"snap": snap}, tmp_path, {})
    await runtime.apply_snapshot(snap, 1, "first", start_jobs=False)
    assert all(spec.durable_mqtt for spec in runtime.specs.values())
    cid = snap["connections"][0]["id"]
    conn = MqttConnector(
        "127.0.0.1", 1883, parse_allowlist(["127.0.0.1:1883"]), "lab",
        clean_session=False, store_events=runtime.mqtt_event_sink(cid),
    )
    assert conn.client._manual_ack
    conn._started = True
    conn._loop = asyncio.get_running_loop()
    conn.client = MagicMock()
    return runtime, conn


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_one_packet_two_event_jobs_cannot_ack_partial_or_full_spool(tmp_path, cancel):
    runtime, conn = await _setup(tmp_path)
    pub = runtime.publisher
    pub.max_pending = 1
    seen = []

    def ack(mid, qos):
        seen.append((mid, qos, pub.spool.pending_count()))
        return 0

    conn.client.ack.side_effect = ack
    worker = asyncio.create_task(asyncio.to_thread(conn.on_message, conn.client, None, _packet()))
    try:
        async with asyncio.timeout(2):
            while pub.storage_error is None:
                await asyncio.sleep(0.01)
        assert conn.durable_pending and not seen
        assert pub.spool.pending_count() == 0 and pub.fast_buffered == 0
        assert pub.spool.connection.execute("PRAGMA synchronous").fetchone()[0] == 1
        if cancel:
            await conn.close()
        else:
            pub.max_pending = 100
        await asyncio.wait_for(worker, 2)
        assert not conn.durable_pending and conn.redeliveries == 1
        assert conn.durable_rows_with_dup_flag == (0 if cancel else 2)
        if cancel:
            assert not seen and not conn.durable_rows
        else:
            assert seen == [(31, 1, 2)] and conn.durable_rows == 2
            assert len({row["signal_id"] for row in pub.spool.pending(10)}) == 2
            assert pub.spool.connection.execute("PRAGMA synchronous").fetchone()[0] == 1
    finally:
        await conn.close()
        await runtime.close()


@pytest.mark.asyncio
async def test_invalid_json_persists_bad_fields_before_ack(tmp_path):
    runtime, conn = await _setup(tmp_path)
    conn.client.ack.return_value = 0
    try:
        msg = _packet()
        msg.dup = False
        msg.payload = b"not JSON"
        await asyncio.to_thread(conn.on_message, conn.client, None, msg)
        assert conn.decode_errors == 1 and conn.durable_rows == 2
        assert conn.redeliveries == conn.durable_rows_with_dup_flag == 0
        assert all(b"INVALID_JSON" in row["payload"] for row in runtime.publisher.spool.pending(2))
        conn.client.ack.assert_called_once_with(31, 1)
    finally:
        await conn.close()
        await runtime.close()


def test_event_mapping_replaces_shared_sink_and_requires_persistent_session():
    snap = _event_snapshot()
    old = build_specs(snap)
    snap["source_fields"][0]["address_json"]["topic"] = "new/#"
    changed = build_specs(snap)
    assert all(changed[k].connection_fingerprint != spec.connection_fingerprint for k, spec in old.items())
    assert len({s.connection_fingerprint for s in changed.values()}) == 1
    with pytest.raises(ConnectorError, match="persistent"):
        MqttConnector("127.0.0.1", 1883, parse_allowlist(["127.0.0.1:1883"]), "lab", store_events=MagicMock())


def test_latest_only_counts_coalescing_separately_from_event_delivery():
    config = _event_snapshot()
    routes = MqttRoutes(config["source_fields"], {})
    events, latest = routes.project([("plant/event", {"reading": n}, "2025-01-01", "") for n in range(10)])
    assert len(events) == 20 and len(latest) == 1
    assert routes.coalesced == 9
