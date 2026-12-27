"""MQTT durable event admission and packet-level ACK ordering."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from paho.mqtt.client import MQTTMessage
import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.mqtt import MqttConnector, _cloud_event_key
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


async def _setup(tmp_path, snap=None):
    snap = snap or _event_snapshot()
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


def _identified(event_id="a", reading=7, *, source="urn:plant:meter", topic="plant/event"):
    msg = MQTTMessage(mid=31, topic=topic.encode())
    msg.qos = 1
    msg.payload = json.dumps({
        "specversion": "1.0", "type": "sensor.reading", "source": source,
        "id": event_id, "data": {"reading": reading}, "fxdedupe": True,
    }).encode()
    msg.properties = SimpleNamespace(ContentType="application/cloudevents+json")
    return msg


@pytest.mark.parametrize("version5", [False, True])
def test_only_structured_cloud_events_with_explicit_identity_qualify(version5):
    packet = _identified()

    def key():
        return _cloud_event_key(packet, json.loads(packet.payload), version5)

    original = key()
    assert original and len(original) == 32
    raw = packet.payload
    packet.payload = raw + b" " * (256 * 1024)
    assert key() is None
    packet.payload = raw
    packet.mid += 1
    packet.dup = True
    assert key() == original
    packet.qos = 0
    assert key() is None
    packet.qos = 1
    packet.properties.ContentType = "application/json"
    assert bool(key()) is not version5
    packet = _identified()
    body = json.loads(packet.payload)
    del body["fxdedupe"]
    packet.payload = json.dumps(body).encode()
    assert bool(key()) is version5
    for attr, value in (
        ("id", None), ("id", 1), ("id", ""), ("id", "x" * 257), ("source", "unqualified"),
        ("type", ""), ("specversion", "0.3"), ("data_base64", "other"),
    ):
        packet.payload = json.dumps({**body, "fxdedupe": True, attr: value}).encode()
        assert key() is None
    packet = _identified()
    packet.payload = b'{"id":"ambiguous",' + packet.payload[1:]
    assert key() is None


@pytest.mark.asyncio
async def test_event_receipts_distinguish_equal_measurements_topics_and_id_reuse(tmp_path, monkeypatch):
    from factorix_acquisition.connectors import mqtt

    monkeypatch.setattr(mqtt, "from_epoch", lambda _: "2026-01-01T00:00:00.000Z")
    snap = _event_snapshot()
    for field in snap["source_fields"]:
        field["address_json"]["jsonpath"] = "$.data.reading"
    runtime, conn = await _setup(tmp_path, snap)
    conn.client.ack.return_value = 0
    try:
        pub = runtime.publisher
        # Even after a sequence reset within the same millisecond, separate
        # source events must retain separate canonical observation UIDs.
        monkeypatch.setattr(pub, "_next_sequence", lambda *_: 1)
        pub.max_pending = 2
        await asyncio.to_thread(conn.on_message, conn.client, None, _identified())
        assert pub.spool.pending_count() == 2
        dup = _identified()
        dup.dup = True
        await asyncio.wait_for(asyncio.to_thread(conn.on_message, conn.client, None, dup), 1)
        assert conn.redeliveries == 1 and conn.deduplicated_rows == 2
        assert conn.durable_rows_with_dup_flag == 0 and conn.durable_rows == 2
        assert conn.client.ack.call_count == 2
        pub.max_pending = 20
        for packet in (_identified("b"), _identified(reading=8), _identified(source="urn:another:meter")):
            await asyncio.to_thread(conn.on_message, conn.client, None, packet)
        # Wildcard only. Same body on another concrete topic is independent.
        await asyncio.to_thread(conn.on_message, conn.client, None, _identified(topic="plant/other"))
        assert pub.spool.pending_count() == conn.durable_rows == 9
        # A producer resend with DUP clear can repeat the same event too.
        await asyncio.to_thread(conn.on_message, conn.client, None, _identified("b"))
        assert conn.deduplicated_rows == 4 and conn.durable_rows == 9
        assert conn.client.ack.call_count == 7
    finally:
        await conn.close()
        await runtime.close()


def _row(uid, tenant="site", epoch=1):
    return uid, tenant, epoch, "2026-01-01", b"payload", 1, "2026-01-01", "field"


def test_receipts_rollback_with_whole_packet_and_only_survive_successful_pruning(tmp_path, monkeypatch):
    from factorix_acquisition.spool import AcquisitionSpool, SpoolCapacityExceeded

    path = tmp_path / "spool.sqlite"
    spool = AcquisitionSpool(path)
    try:
        with pytest.raises(SpoolCapacityExceeded):
            spool.add_durable([_row("a")], receipts={"a": b"x"}, max_bytes=1024)
        assert spool.pending_count() == 0
        assert not spool.connection.execute("SELECT 1 FROM sqlite_master WHERE name='mqtt_receipts'").fetchone()
        original = spool._reserve_bytes

        def fail_after_insert(*args):
            if spool.connection.execute("SELECT count(*) FROM mqtt_receipts").fetchone()[0]:
                raise SpoolCapacityExceeded("late failure")
            original(*args)

        monkeypatch.setattr(spool, "_reserve_bytes", fail_after_insert)
        with pytest.raises(SpoolCapacityExceeded):
            spool.add_durable([_row("a"), _row("b")], receipts={"a": b"x", "b": b"y"})
        assert spool.pending_count() == 0
        assert not spool.connection.execute("SELECT 1 FROM sqlite_master WHERE name='mqtt_receipts'").fetchone()
        monkeypatch.setattr(spool, "_reserve_bytes", original)
        assert spool.add_durable([_row("a"), _row("b")], receipts={"a": b"x", "b": b"y"}) == 2
        spool.mark_sent(["a"])
        spool.mark_state(["b"], "DEAD")
        assert spool.prune("2027") == 2
        spool.close()
        spool = AcquisitionSpool(path)
        assert spool.add_durable([_row("c"), _row("d")], receipts={"c": b"x", "d": b"y"}) == 1
        assert [r["event_uid"] for r in spool.pending(10)] == ["d"]
        spool.purge_tenant("site")
        assert spool.add_durable([_row("e")], receipts={"e": b"x"}) == 1
    finally:
        spool.close()


def test_receipt_limit_and_expiry_favor_reacceptance_without_dropping_pending(tmp_path, monkeypatch):
    import factorix_acquisition.spool as mod

    monkeypatch.setattr(mod, "MQTT_RECEIPT_LIMIT", 2)
    spool = mod.AcquisitionSpool(tmp_path / "spool.sqlite")
    try:
        for uid, key in (("a", b"x"), ("b", b"y"), ("c", b"z"), ("d", b"x")):
            assert spool.add_durable([_row(uid)], receipts={uid: key}) == 1
        assert spool.connection.execute("SELECT count(*) FROM mqtt_receipts").fetchone()[0] == 2
        assert spool.add_durable([_row("e")], receipts={"e": b"x"}) == 0
        with spool.connection:
            spool.connection.execute("UPDATE mqtt_receipts SET stored_s=0")
        assert spool.add_durable([_row("f")], receipts={"f": b"x"}) == 1
        assert [r["event_uid"] for r in spool.pending(10)] == list("abcdf")
    finally:
        spool.close()


def test_receipt_partial_fanout_never_acknowledges_missing_destination_when_full(tmp_path):
    from factorix_acquisition.spool import AcquisitionSpool, SpoolCapacityExceeded

    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    try:
        assert spool.add_durable([_row("a")], receipts={"a": b"x"}) == 1
        rows = [_row("b"), _row("c")]
        receipts = {"b": b"x", "c": b"y"}
        with pytest.raises(SpoolCapacityExceeded):
            spool.add_durable(rows, receipts=receipts, max_pending=1)
        assert spool.pending_count() == 1
        assert spool.add_durable(rows, receipts=receipts, max_pending=2) == 1
        assert [r["event_uid"] for r in spool.pending(10)] == ["a", "c"]
    finally:
        spool.close()
