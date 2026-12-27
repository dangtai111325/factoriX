"""Run only with an explicitly supplied, isolated loopback Mosquitto fixture."""

import asyncio
import os
from uuid import uuid4

import paho.mqtt.client as mqtt
import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors.mqtt import MqttConnector


pytestmark = pytest.mark.skipif(
    os.getenv("FACTORIX_ENVIRONMENT") != "test" or os.getenv("FACTORIX_MQTT_TEST_LOOPBACK") != "1",
    reason="Requires disposable Mosquitto on an isolated loopback interface.",
)


async def _ack_barrier(conn, topic):
    # Dispatch can precede Paho's PUBACK. First wait for its callback to
    # finish, then cross any PUBACK queued during the callback on this socket.
    for i in (1, 2):
        barrier = f"{topic}-barrier-{i}"
        conn.set_topics("barrier", [(barrier, 1)])
        assert await conn.wait_subscribed([barrier]) == {barrier: 1}


def _publish(topic):
    publisher = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    publisher.connect("127.0.0.1")
    publisher.loop_start()
    try:
        result = publisher.publish(topic, b'{"reading":5}', qos=1)
        result.wait_for_publish(3)
        assert result.is_published()
    finally:
        publisher.disconnect()
        publisher.loop_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["3.1.1", "5"])
async def test_actual_suback_before_message_and_after_reconnect(version):
    client_id = f"lab-{uuid4().hex}"
    topic = f"lab/{client_id}/data"
    for resumed in (False, True):
        conn = MqttConnector(
            "127.0.0.1", 1883, parse_allowlist(["127.0.0.1:1883"]), client_id,
            clean_session=False, protocol_version=version,
        )
        listener = conn.add_listener(topics=[topic])
        conn.set_topics("job", [(topic, 1), (topic + "/+", 0)])
        try:
            await conn.start()
            await conn.wait_connected(3)
            assert await conn.wait_subscribed([topic, topic + "/+"]) == {topic: 1, topic + "/+": 0}
            assert conn.session_present is resumed
            assert listener.queue.empty()
            await asyncio.to_thread(_publish, topic)
            row = await asyncio.wait_for(listener.queue.get(), 3)
            assert row[0] == topic and row[1] == {"reading": 5}
            if not resumed:
                await _ack_barrier(conn, topic)
        finally:
            await conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["3.1.1", "5"])
async def test_unacknowledged_event_survives_client_restart_after_sqlite_commit(tmp_path, version):
    from factorix_acquisition.jobs import build_specs
    from factorix_acquisition.mapping import Sample
    from factorix_acquisition.publisher import ObservationPublisher
    from factorix_acquisition.spool import AcquisitionSpool

    tenant, connection, job, field, signal, resource = (str(uuid4()) for _ in range(6))
    topic = f"lab/{connection}/event"
    spec = build_specs({
        "connections": [{"id": connection, "tenant_id": tenant, "protocol": "mqtt"}],
        "jobs": [{"id": job, "connection_id": connection, "mode": "SUBSCRIBE"}],
        "source_fields": [{"id": field, "acquisition_job_id": job,
                           "address_json": {"topic": topic, "delivery_policy": "ALL_EVENTS"}}],
        "signal_bindings": [{"source_field_id": field, "signal_id": signal, "resource_id": resource,
                             "tenant_id": tenant, "data_type": "int64"}],
    })[job]
    path = tmp_path / "events.sqlite"
    committed = asyncio.Event()

    for restart in (False, True):
        committed.clear()
        spool = AcquisitionSpool(path)
        pub = ObservationPublisher(None, spool)
        assert spool.pending_count() == int(restart)

        async def persist(message, invalid):
            assert message[0] == topic and not invalid
            sample = Sample(field, message[1]["reading"], received_time=message[2])
            count = await pub.persist_mqtt_events([(spec, [sample])])
            committed.set()
            if not restart:
                # Terminate the client just after commit and before PUBACK.
                await asyncio.Event().wait()
            return count

        conn = MqttConnector(
            "127.0.0.1", 1883, parse_allowlist(["127.0.0.1:1883"]), connection,
            clean_session=False, protocol_version=version, store_events=persist,
        )
        conn.set_topics("job", [(topic, 1)])
        try:
            await conn.start()
            await conn.wait_connected(3)
            if not restart:
                assert await conn.wait_subscribed([topic]) == {topic: 1}
                await asyncio.to_thread(_publish, topic)
            await asyncio.wait_for(committed.wait(), 3)
            if restart:
                assert conn.session_present and conn.redeliveries >= 1
                assert await conn.wait_subscribed([topic]) == {topic: 1}
                assert spool.pending_count() >= 1
                assert conn.durable_rows_with_dup_flag == conn.durable_rows == spool.pending_count() - 1
                print(f"MQTT {version}: one input, recovered rows={spool.pending_count()}, "
                      f"DUP packets={conn.redeliveries}, rows written from DUP={conn.durable_rows_with_dup_flag}")
            else:
                assert conn.durable_pending and spool.pending_count() == 1
        finally:
            await asyncio.wait_for(conn.close(), 3)
            spool.close()


@pytest.mark.asyncio
async def test_mixed_connection_persists_both_event_jobs_and_throttles_latest_only(tmp_path):
    from types import SimpleNamespace
    from factorix_acquisition.jobs import build_specs
    from factorix_acquisition.publisher import ObservationPublisher
    from factorix_acquisition.runtime import AcquisitionRuntime
    from factorix_acquisition.spool import AcquisitionSpool

    connection, tenant = str(uuid4()), str(uuid4())
    topic = f"lab/{connection}/mixed"
    snapshot = {
        "connections": [{"id": connection, "tenant_id": tenant, "protocol": "mqtt", "config_json": {
            "host": "127.0.0.1", "client_id": connection, "clean_session": False, "qos": 1,
        }}],
        "jobs": [], "source_fields": [], "signal_bindings": [],
    }
    for policy in ("ALL_EVENTS", "ALL_EVENTS", "LATEST_ONLY"):
        job, field = str(uuid4()), str(uuid4())
        snapshot["jobs"].append({"id": job, "connection_id": connection})
        snapshot["source_fields"].append({
            "id": field, "acquisition_job_id": job,
            "address_json": {"topic": topic, "jsonpath": "$.reading", "delivery_policy": policy},
        })
        snapshot["signal_bindings"].append({
            "source_field_id": field, "signal_id": str(uuid4()), "resource_id": str(uuid4()),
            "tenant_id": tenant, "data_type": "int64",
        })
    spool = AcquisitionSpool(tmp_path / "mixed.sqlite")
    pub = ObservationPublisher(SimpleNamespace(), spool)
    runtime = AcquisitionRuntime(
        config_provider=None, control_plane=SimpleNamespace(finish_commissioning=None),
        publisher=pub, allowlist=["127.0.0.1:1883"],
    )
    runtime.specs = build_specs(snapshot)
    runtime.snapshot = snapshot
    try:
        assert runtime.ensure_jobs_running() == 3
        async with asyncio.timeout(5):
            while not runtime.connectors:
                await asyncio.sleep(0.01)
            conn = runtime.connectors[connection][1]
            while len(conn._topics_by_owner) != 3:
                await asyncio.sleep(0.01)
            await conn.wait_connected(3)
            await conn.wait_subscribed([topic])
            await asyncio.to_thread(_publish, topic)
            while pub.fast_buffered == 0:
                await asyncio.sleep(0.01)
            assert pub.fast_buffered == 1
            assert conn.durable_rows == 2 and spool.pending_count() == 2
            assert conn.durable_rows_with_dup_flag == 0
            assert len({row["signal_id"] for row in spool.pending(10)}) == 2
            assert runtime.connection_report()[connection]["samples"] == 3
    finally:
        await runtime._demote()
        spool.close()


def _publish_structured(topic, event_id, version):
    import json

    mqtt5 = version == "5"
    publisher = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5 if mqtt5 else mqtt.MQTTv311)
    publisher.connect("127.0.0.1")
    publisher.loop_start()
    try:
        props = None
        event = {
            "specversion": "1.0", "source": "urn:plant:meter", "id": event_id,
            "type": "sensor.reading", "data": {"reading": 5},
        }
        if mqtt5:
            props = mqtt.Properties(mqtt.PacketTypes.PUBLISH)
            props.ContentType = "application/cloudevents+json"
        else:
            event["fxdedupe"] = True
        result = publisher.publish(topic, json.dumps(event).encode(), qos=1, properties=props)
        result.wait_for_publish(3)
        assert result.is_published()
    finally:
        publisher.disconnect()
        publisher.loop_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["3.1.1", "5"])
@pytest.mark.parametrize("pruned", [False, True])
async def test_identified_event_survives_restart_after_commit_before_puback(tmp_path, version, pruned):
    from types import SimpleNamespace
    from factorix_acquisition.jobs import build_specs
    from factorix_acquisition.publisher import ObservationPublisher
    from factorix_acquisition.runtime import AcquisitionRuntime
    from factorix_acquisition.spool import AcquisitionSpool

    tenant, connection = str(uuid4()), str(uuid4())
    topic = f"lab/{connection}/event"
    snap = {
        "connections": [{"id": connection, "tenant_id": tenant, "protocol": "mqtt"}],
        "jobs": [], "source_fields": [], "signal_bindings": [],
    }
    for _ in range(2):
        job, field = str(uuid4()), str(uuid4())
        snap["jobs"].append({"id": job, "connection_id": connection, "mode": "SUBSCRIBE"})
        snap["source_fields"].append({
            "id": field, "acquisition_job_id": job,
            "address_json": {"topic": topic, "jsonpath": "$.data.reading", "delivery_policy": "ALL_EVENTS"},
        })
        snap["signal_bindings"].append({
            "source_field_id": field, "signal_id": str(uuid4()), "resource_id": str(uuid4()),
            "tenant_id": tenant, "data_type": "int64",
        })
    path = tmp_path / "events.sqlite"
    for restart in range(3):
        spool = AcquisitionSpool(path)
        publisher = ObservationPublisher(None, spool, max_pending=2)
        runtime = AcquisitionRuntime(
            config_provider=None, control_plane=SimpleNamespace(finish_commissioning=None), publisher=publisher,
        )
        runtime.specs = build_specs(snap)
        sink = runtime.mqtt_event_sink(connection)
        committed = asyncio.Event()

        async def persist(message, invalid, **kwargs):
            result = await sink(message, invalid, **kwargs)
            if not restart:
                committed.set()
                await asyncio.Event().wait()  # Simulate loss before PUBACK.
            return result

        conn = MqttConnector(
            "127.0.0.1", 1883, parse_allowlist(["127.0.0.1:1883"]), connection,
            clean_session=False, protocol_version=version, store_events=persist,
        )
        conn.set_topics("job", [(topic, 1)])
        try:
            async with asyncio.timeout(8):
                await conn.start()
                await conn.wait_connected(3)
                assert await conn.wait_subscribed([topic]) == {topic: 1}
                if not restart:
                    await asyncio.to_thread(_publish_structured, topic, "first", version)
                    await committed.wait()
                    first = {row["event_uid"] for row in spool.pending(10)}
                    assert len(first) == 2 and conn.durable_pending
                    if pruned:
                        spool.mark_sent(list(first))
                        assert spool.prune("9999") == 2
                elif restart == 1:
                    while not conn.deduplicated_rows:
                        await asyncio.sleep(0.01)
                    assert conn.session_present and conn.redeliveries == 1
                    assert conn.deduplicated_rows == 2 and conn.durable_rows == 0
                    assert {r["event_uid"] for r in spool.pending(10)} == (set() if pruned else first)
                    publisher.max_pending = 4
                    await asyncio.to_thread(_publish_structured, topic, "second", version)
                    while conn.durable_rows < 2:
                        await asyncio.sleep(0.01)
                    assert len(first | {r["event_uid"] for r in spool.pending(10)}) == 4
                    await _ack_barrier(conn, topic)
                else:
                    # A further resume must see no unacknowledged packet.
                    await _ack_barrier(conn, topic)
                    assert conn.session_present and conn.redeliveries == 0
                    assert conn.deduplicated_rows == conn.durable_rows == 0
                    assert spool.pending_count() == (2 if pruned else 4)
                    print(f"MQTT {version}, pruned={pruned}: two jobs, DUP rows skipped=2, distinct rows=4, next resume empty")
        finally:
            await asyncio.wait_for(conn.close(), 3)
            spool.close()
