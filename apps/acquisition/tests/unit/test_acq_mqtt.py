"""MQTT asyncio bridge, subscription diffing and message-to-field mapping in factorix_acquisition."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from paho.mqtt.client import MQTTMessage

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors.mqtt import MqttConnector, MqttListener
from factorix_acquisition.jobs import FieldThrottle, MqttRoutes, map_mqtt_messages
from factorix_acquisition.mapping import Sample

ALLOW = parse_allowlist(["127.0.0.1:1883"])
CONFIG = {"host": "127.0.0.1", "port": 1883, "topics": ["uns/#"]}


def _message(topic: str, payload: dict) -> MQTTMessage:
    msg = MQTTMessage(topic=topic.encode())
    msg.payload = json.dumps(payload).encode()
    return msg


def _field(fid: str, topic: str, path: str, **extra: object) -> dict:
    policy = extra.pop("delivery_policy", None)
    item = {"id": fid, "address_json": {"topic": topic, "jsonpath": path, **extra}}
    if policy:
        item["delivery_policy"] = policy
    return item


@pytest.mark.asyncio
async def test_on_message_reaches_listener_with_arrival_time() -> None:
    connector = MqttConnector("127.0.0.1", 1883, ALLOW, "test-bridge")
    connector._loop = asyncio.get_running_loop()
    listener = connector.add_listener(topics=["factory/+/condition"])
    other = connector.add_listener(topics=["other/#"])
    for i in range(3):
        connector.on_message(None, None, _message(f"factory/m{i}/condition", {"v": i}))
    connector.on_message(None, None, MQTTMessage(topic=b"factory/x/condition"))
    await asyncio.sleep(0.01)
    items = listener.drain_nowait()
    assert [item[1]["v"] for item in items] == [0, 1, 2]
    assert [item[3] for item in items] == [json.dumps({"v": i}) for i in range(3)]
    assert all(item[2].endswith("Z") and len(item[2]) == 24 for item in items)
    assert other.drain_nowait() == []
    assert connector.decode_errors == 1
    assert connector.last_message_at == items[-1][2]


@pytest.mark.asyncio
async def test_listener_drops_oldest_when_full() -> None:
    connector = MqttConnector("127.0.0.1", 1883, ALLOW, "test-cap")
    connector._loop = asyncio.get_running_loop()
    listener = connector.add_listener(maxsize=10)
    for i in range(15):
        connector.on_message(None, None, _message(f"t/{i}", {"i": i}))
    await asyncio.sleep(0.01)
    assert listener.dropped == 5
    assert [item[1]["i"] for item in listener.drain_nowait()] == list(range(5, 15))


@pytest.mark.asyncio
async def test_topic_set_changes_without_rebuilding_client() -> None:
    connector = MqttConnector("127.0.0.1", 1883, ALLOW, "fx-qos")
    connector.client = MagicMock()
    connector.client.subscribe.side_effect = [(0, 11), (0, 12)]
    connector._loop = asyncio.get_running_loop()
    connector._connected_event = asyncio.Event()
    connector.set_topics("job1", [("a/1", 2)])
    connector.client.subscribe.assert_not_called()
    connector._connected(0, "Success")
    connector.client.subscribe.assert_called_with([("a/1", 2)])
    connector.set_topics("job2", [("a/2", 1)])
    connector.client.subscribe.assert_called_with([("a/2", 1)])
    connector.set_topics("job1", [])
    connector.client.unsubscribe.assert_called_with(["a/1"])
    assert connector.wanted_topics() == {"a/2": 1}


@pytest.mark.asyncio
async def test_auth_failure_is_reported() -> None:
    connector = MqttConnector("127.0.0.1", 1883, ALLOW, "fx-auth")
    connector._loop = asyncio.get_running_loop()
    connector._connected_event = asyncio.Event()
    connector._connected(135, "Not authorized")
    assert connector.state == "AUTH_FAILED" and connector.last_error_code == "AUTH"
    connector._set_down("NETWORK", "lost")
    assert connector.state == "AUTH_FAILED"


def test_all_events_keeps_every_message_in_order() -> None:
    messages = [("uns/s/m1/count", {"counter": i, "source_timestamp": f"2026-11-05T01:00:0{i}Z"}, f"2026-11-06T00:00:0{i}.000Z") for i in (1, 2, 3)]
    events, latest = map_mqtt_messages([_field("f", "uns/s/m1/count", "$.counter", delivery_policy="ALL_EVENTS")], CONFIG, messages)
    assert latest == {}
    assert [s.value for s in events] == [1, 2, 3]
    assert [s.source_time for s in events] == ["2026-11-05T01:00:01.000Z", "2026-11-05T01:00:02.000Z", "2026-11-05T01:00:03.000Z"]
    assert [s.received_time for s in events] == [m[2] for m in messages]


def test_latest_only_coalesces_to_newest() -> None:
    messages = [("uns/s/m1/temp", {"temperature": t}, "r") for t in (25.1, 25.4, 25.8)]
    events, latest = map_mqtt_messages([_field("f", "uns/s/m1/temp", "$.temperature")], CONFIG, messages)
    assert events == [] and latest["f"].value == 25.8 and latest["f"].quality == "GOOD"


def test_routing_by_topic_and_wildcards() -> None:
    fields = [
        _field("m1", "factory/work/M1/condition", "$.noise"),
        _field("m2", "factory/work/+/condition", "$.noise"),
    ]
    events, latest = map_mqtt_messages(fields, CONFIG, [("factory/work/M2/condition", {"noise": 60.3}, "r")])
    assert "m1" not in latest
    assert latest["m2"].value == 60.3


def test_missing_skip_vs_bad() -> None:
    messages = [("uns/m1/status", {"other": 1}, "r")]
    _, skip = map_mqtt_messages([_field("s", "uns/m1/status", "$.status", missing="SKIP")], CONFIG, messages)
    assert skip == {}
    _, bad = map_mqtt_messages([_field("b", "uns/m1/status", "$.status", missing="BAD")], CONFIG, messages)
    assert bad["b"].quality == "BAD" and bad["b"].reason == "FIELD_MISSING"


def test_latest_only_throttle_is_per_field_not_per_job() -> None:
    def sample(fid: str, value: int) -> Sample:
        return Sample(fid, value, "GOOD", None, None, "2026-11-06T08:00:00.000Z")

    throttle = FieldThrottle(1.0)
    throttle.offer({"m1.temp": sample("m1.temp", 1)})
    assert [s.value for s in throttle.due(0.0)] == [1]
    throttle.offer({"m2.temp": sample("m2.temp", 2)})
    assert [s.field_id for s in throttle.due(0.3)] == ["m2.temp"]
    throttle.offer({"m1.temp": sample("m1.temp", 3)})
    assert throttle.due(0.5) == [] and throttle.wait(0.5) == pytest.approx(0.5)
    throttle.offer({"m1.temp": sample("m1.temp", 4)})
    assert [s.value for s in throttle.due(1.0)] == [4]
    assert throttle.wait(1.0) is None


def test_exact_topics_skip_linear_matching_at_listener_and_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    fields = [_field(f"f{i}", f"line/{i}", "$.v") for i in range(500)]
    routes = MqttRoutes(fields, CONFIG)
    listener = MqttListener(topics=list(routes.topics))

    def unexpected_match(*_args):
        pytest.fail("literal topic should not require a wildcard match")

    monkeypatch.setattr("paho.mqtt.client.topic_matches_sub", unexpected_match)
    for i in range(501):
        listener.put((f"line/{i}", {"v": i}, "r", ""))
    messages = listener.drain_nowait()
    assert len(messages) == 500
    events, latest = routes.project(messages)
    assert not events and [s.value for s in latest.values()] == list(range(500))
    assert routes.project([("line/0", {"v": 888}, "r", "")])[1]["f0"].value == 888


def test_exact_and_overlapping_wildcards_keep_field_order_and_policy() -> None:
    fields = [
        _field("first", "line/+", "$.v", delivery_policy="ALL_EVENTS", qos=0),
        _field("second", "line/a", "$.v", delivery_policy="ALL_EVENTS", qos=1),
        _field("third", "line/#", "$.v", delivery_policy="ALL_EVENTS", qos=1),
        _field("fourth", "line/+", "$.other", delivery_policy="ALL_EVENTS", qos=2),
        _field("last", "line/a", "$.v", qos=2),
        _field("default", "", "$.v"),
        _field("system", "$SYS/load", "$.v"),
    ]
    routes = MqttRoutes(fields, CONFIG)
    assert routes.topics == {"line/+": 2, "line/a": 2, "line/#": 1, "uns/#": 1, "$SYS/load": 1}
    events, latest = routes.project([
        ("line/a", {"v": 3, "other": 4}, "r", ""),
        ("line/a", {"v": 5, "other": 6}, "s", ""),
        ("uns/m1", {"v": 8}, "t", ""),
        ("$SYS/load", {"v": 9}, "u", ""),
    ])
    assert [s.field_id for s in events] == ["first", "second", "third", "fourth"] * 2
    assert [s.value for s in events] == [3, 3, 3, 4, 5, 5, 5, 6]
    assert {fid: s.value for fid, s in latest.items()} == {"last": 5, "default": 8, "system": 9}


def test_root_wildcard_still_excludes_system_topics() -> None:
    listener = MqttListener(topics=["#"])
    message = ("$SYS/load", {"v": 9}, "r", "")
    listener.put(message)
    assert not listener.drain_nowait()
    assert map_mqtt_messages([_field("all", "#", "$.v")], CONFIG, [message]) == ([], {})


@pytest.mark.asyncio
async def test_suback_tracks_each_filter_and_never_attributes_a_late_ack_to_a_replacement():
    from factorix_acquisition.connectors.errors import ConnectorError

    conn = MqttConnector("127.0.0.1", 1883, ALLOW, "test-acks")
    conn._loop = asyncio.get_running_loop()
    conn.client = MagicMock()
    conn.client.subscribe.side_effect = [(0, 1), (0, 2), (0, 3), (0, 4)]
    conn._connected(0, "ok")
    conn.set_topics("job", [("ok", 1), ("bad", 1)])
    with pytest.raises(ConnectorError, match="SUBACK"):
        await conn.wait_subscribed(["ok"], 0.01)
    conn._on_subscribe(None, None, 1, [0, 128])
    assert await conn.wait_subscribed(["ok"]) == {"ok": 0}
    with pytest.raises(ConnectorError, match=r"bad \(0x80\)"):
        await conn.wait_subscribed(["ok", "bad"])
    conn.set_topics("job", [("new", 1)])
    conn.set_topics("job", [("new", 2)])
    conn._suback(2, [1])
    assert not conn._subscribed
    conn._suback(3, [2])
    assert await conn.wait_subscribed(["new"]) == {"new": 2}
    conn._set_down("NETWORK", "disconnected")
    with pytest.raises(ConnectorError, match="disconnected"):
        await conn.wait_subscribed(["new"])
    conn._connected(0, "reconnected")
    assert not conn._subscribed
    conn._suback(4, [])
    with pytest.raises(ConnectorError, match="missing reason"):
        await conn.wait_subscribed(["new"])


@pytest.mark.asyncio
async def test_unsent_subscription_is_distinct_from_waiting_for_a_broker():
    from factorix_acquisition.connectors.errors import ConnectorError

    conn = MqttConnector("127.0.0.1", 1883, ALLOW, "test-unsent")
    conn.client = MagicMock()
    conn.client.subscribe.return_value = (4, None)
    conn._connected(0, "ok")
    conn.set_topics("job", [("unsent", 1)])
    with pytest.raises(ConnectorError, match="request not sent"):
        await conn.wait_subscribed(["unsent"])


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [0, 128])
async def test_commissioning_suback_is_separate_from_sample_evidence(monkeypatch, reason):
    from unittest.mock import AsyncMock
    from factorix_acquisition import commissioning
    from factorix_acquisition.commissioning import Commissioner, Stages

    conn = MqttConnector("127.0.0.1", 1883, ALLOW, "test-probe")
    conn.client = MagicMock()
    conn._loop = asyncio.get_running_loop()
    conn._connected(0, "ok")

    def send(filters):
        assert filters == [("uns/#", 0)]
        conn._on_subscribe(None, None, 15, [reason])
        return 0, 15

    conn.client.subscribe.side_effect = send
    monkeypatch.setattr(conn, "start", AsyncMock())
    commissioner = Commissioner(AsyncMock(), lambda *_: ALLOW, AsyncMock())
    monkeypatch.setattr(commissioner, "_mqtt_connector", AsyncMock(return_value=conn))
    monkeypatch.setattr(commissioning, "SAMPLE_WAIT_S", 0.01)
    stages = Stages(["REACH", "AUTH", "SUBSCRIBE", "SAMPLE", "MAP"])
    passed, _ = await commissioner._probe_mqtt({}, {**CONFIG, "qos": 0}, [], stages, "FULL", ALLOW)
    assert not passed
    if reason == 0:
        assert stages.by_name["SUBSCRIBE"]["status"] == "PASSED"
        assert "QoS 0" in stages.by_name["SUBSCRIBE"]["detail"]
        assert stages.by_name["SAMPLE"]["status"] == "FAILED"
    else:
        assert stages.by_name["SUBSCRIBE"]["status"] == "FAILED"
        assert stages.by_name["SAMPLE"]["status"] == "NOT_TESTED"
