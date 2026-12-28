"""D/E wire boundaries, synthetic credentials, no external sockets or live receivers."""

import hashlib
import hmac
import json
import sqlite3
import ssl
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from factorix.application.integration_access import Grant, Scope
from factorix.application.integration_outputs import transport, worker
from factorix.application.integration_outputs.contracts import Output, OutputInput
from factorix.platform.errors import AppError
from test_integration_admin_http import setup as admin_setup

SECRET = "test-only-outbound-signing-secret"
ENDPOINT = "https://receiver.example/events"


class Broker:
    """The broker may accept a QoS 1 publish while the acknowledgement is lost."""

    def __init__(self, client_id, received, acknowledge):
        self.client_id = client_id
        self.received = received
        self.acknowledge = acknowledge
        self.calls = 0

    def connect(self, host, port, keepalive):
        assert (host, port, keepalive) == ("broker.example", 8883, 30)
        self.on_connect(self, None, None, SimpleNamespace(is_failure=False), None)

    def publish(self, topic, raw, *, qos, retain):
        self.received.append((self.client_id, topic, json.loads(raw), qos, retain))
        return SimpleNamespace(is_published=lambda: self.acknowledge)

    def loop(self, timeout):
        self.calls += 1
        return transport.mqtt.MQTT_ERR_CONN_LOST

    def disconnect(self):
        pass


def test_d01_d03_d05_d06_three_producers_qos_ack_loss_and_no_retained(monkeypatch):
    received = []
    acknowledge = iter([False, True, True, True])
    monkeypatch.setattr(transport, "_PinnedMQTT",
                        lambda destination, pin, client_id: Broker(client_id, received, next(acknowledge)))
    target = transport.parse_endpoint("mqtt", "mqtts://broker.example:8883")
    producers = [uuid4() for _ in range(3)]
    outputs = [uuid4() for _ in producers]
    events = [uuid4() for _ in producers]
    for index, (origin, output, event) in enumerate(zip(producers, outputs, events)):
        points = [uuid4(), uuid4()]
        grants = frozenset(Grant(origin, "signal", point) for point in points)
        config = OutputInput(name="Producer", endpoint=target.url, kind="mqtt", topic=f"factorix/{origin}/values",
                             trigger="periodic", interval_ms=1000, point_ids=points,
                             scope=Scope(frozenset({"values.read"}), grants).to_dict())
        assert config.validated_scope(origin).grants == grants
        with pytest.raises(AppError):
            config.validated_scope(uuid4())
        payload = json.dumps({"origin_id": str(origin), "event_id": str(event), "items": [
            {"point_id": str(point), "origin_id": str(origin), "freshness": "STALE",
             "quality": "UNCERTAIN", "acquired_at": "2026-01-01T00:00:00Z"} for point in points
        ]}).encode()
        if index == 0:
            assert transport._mqtt(target, "192.0.2.1", config.topic, payload, output, {}).status == "RETRY"
        assert transport._mqtt(target, "192.0.2.1", config.topic, payload, output, {}).status == "SUCCESS"
    assert received[0] == received[1]
    assert {r[0] for r in received} == {"fx-" + output.hex for output in outputs}
    assert len({r[1] for r in received}) == 3
    assert all(r[3:] == (1, False) and r[2]["items"][0]["freshness"] == "STALE" for r in received)
    effects = {(r[2]["origin_id"], r[2]["event_id"]) for r in received}
    assert len(received) == 4 and len(effects) == 3


@pytest.mark.asyncio
async def test_d06_e04_tls_and_egress_fail_closed_without_secret(monkeypatch, caplog):
    output = {"id": uuid4(), "kind": "mqtt", "endpoint": "mqtts://broker.example", "topic": "fixture"}
    dial = AsyncMock()
    monkeypatch.setattr(transport, "_mqtt", dial)
    monkeypatch.setenv("FACTORIX_INTEGRATION_EGRESS", "other.example:8883=192.0.2.1")
    result = await transport.deliver(output, b"{}", {"password": SECRET}, uuid4(), uuid4(), uuid4())
    assert result == transport.Result("FAILED", "ENDPOINT_DENIED")
    dial.assert_not_called()
    monkeypatch.setattr(transport, "resolve", AsyncMock(return_value="192.0.2.1"))

    def tls_failure(*args):
        raise ssl.SSLCertVerificationError(SECRET)

    monkeypatch.setattr(transport, "_mqtt", tls_failure)
    result = await transport.deliver(output, b"{}", {"password": SECRET}, uuid4(), uuid4(), uuid4())
    assert result == transport.Result("FAILED", "TLS_REJECTED")
    assert SECRET not in caplog.text + repr(result)


def verify(headers, body, key, now):
    stamp = headers["X-Factorix-Timestamp"]
    expected = hmac.new(key.encode(), stamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    return abs(now - int(stamp)) <= 60 and hmac.compare_digest(headers["X-Factorix-Signature"], "v1=" + expected)


@pytest.mark.asyncio
async def test_e01_e02_e05_durable_receiver_retry_and_key_change(monkeypatch, tmp_path):
    database = tmp_path / "evidence.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE effects(event TEXT PRIMARY KEY, delivery TEXT, test INTEGER)")
    attempts = []
    output = {"id": uuid4(), "kind": "webhook", "endpoint": ENDPOINT}
    monkeypatch.setattr(transport, "resolve", AsyncMock(return_value="192.0.2.1"))

    async def receiver(target, pin, body, headers):
        assert verify(headers, body, SECRET, int(transport.time.time()))
        event = headers["X-Factorix-Event-Id"]
        delivery = headers["X-Factorix-Delivery-Id"]
        payload = json.loads(body)
        assert payload["event_id"] == event
        attempts.append((event, delivery, headers["X-Factorix-Attempt-Id"]))
        with sqlite3.connect(database) as db:
            db.execute("INSERT OR IGNORE INTO effects VALUES(?,?,?)", (event, delivery, payload["test"]))
        if len(attempts) == 1:
            raise httpx.ReadTimeout("response was lost")
        return transport.Result("SUCCESS", http_status=204)

    monkeypatch.setattr(transport, "_webhook", receiver)
    for is_test in (True, False):
        event, delivery = uuid4(), uuid4()
        raw = json.dumps({"event_id": str(event), "test": is_test,
                          "event": "integration.test" if is_test else "report.completed"}).encode()
        if is_test:
            result = await transport.deliver(output, raw, {"secret": SECRET}, event, delivery, uuid4())
            assert result.status == "RETRY"
        result = await transport.deliver(output, raw, {"secret": SECRET}, event, delivery, uuid4())
        assert result.status == "SUCCESS"
    assert attempts[0][:2] == attempts[1][:2] and attempts[0][2] != attempts[1][2]
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT test FROM effects ORDER BY test").fetchall() == [(0,), (1,)]
    headers = transport.webhook_headers(SECRET, raw, event, delivery, uuid4(), 100)
    assert verify(headers, raw, SECRET, 160)
    assert not verify(headers, raw, SECRET, 161)
    assert not verify(headers, raw + b" ", SECRET, 100)
    assert not verify(headers, raw, "new-signing-secret", 100)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 410, 429, 503, 204])
async def test_e03_e04_delivery_classification_and_backoff(monkeypatch, status):
    output = {"id": uuid4(), "kind": "webhook", "endpoint": ENDPOINT}
    monkeypatch.setattr(transport, "resolve", AsyncMock(return_value="192.0.2.1"))
    real_client = httpx.AsyncClient

    async def handle(request):
        assert request.headers["host"] == "receiver.example"
        assert request.extensions["sni_hostname"] == "receiver.example"
        assert verify(request.headers, request.content, SECRET, int(transport.time.time()))
        return httpx.Response(status, stream=httpx.ByteStream(b""), headers={"retry-after": "30"} if status == 429 else {})

    monkeypatch.setattr(transport.httpx, "AsyncClient",
                        lambda **kw: real_client(**kw, transport=httpx.MockTransport(handle)))
    result = await transport.deliver(output, b"{}", {"secret": SECRET}, uuid4(), uuid4(), uuid4())
    assert result.http_status == status
    if status in {429, 503}:
        assert result.status == "RETRY"
        assert worker.retry_delay(1, result.retry_after) >= (30 if status == 429 else 1.7)
        assert worker.retry_delay(100, 999) == 300
    else:
        assert result.status == ("SUCCESS" if status == 204 else "FAILED")



@pytest.mark.parametrize("unsupported", [
    {"qos": 2}, {"qos": False}, {"qos": "0"}, {"qos": 0, "trigger": "alarm"}, {"qos": 0, "trigger": "report"},
    {"deadband": 0}, {"deadband": -1}, {"deadband": "2"}, {"deadband": float("nan")}, {"deadband": float("inf")},
    {"deadband": 2, "trigger": "periodic"}, {"retain": True},
])
def test_d02_d03_d05_unsupported_options_cannot_be_silently_accepted(unsupported):
    origin, point = uuid4(), uuid4()
    body = dict(name="Synthetic", kind="mqtt", endpoint="mqtts://broker.example:8883",
                topic=f"factorix/{origin}/latest", trigger="change", interval_ms=1000, point_ids=[point],
                scope=Scope(frozenset({"values.read"}), frozenset({Grant(origin, "signal", point)})).to_dict())
    with pytest.raises(ValidationError) as error:
        OutputInput.model_validate({**body, **unsupported})
    if "retain" in unsupported:
        assert error.value.errors()[0]["type"] == "extra_forbidden"
    assert OutputInput.model_validate({**body, "qos": 0, "deadband": 2}).deadband == 2
    with pytest.raises(ValidationError):
        OutputInput.model_validate({**body, "kind": "webhook", "endpoint": ENDPOINT, "topic": None, "qos": 1})


@pytest.mark.asyncio
async def test_d03_qos0_local_completion_without_puback(monkeypatch):
    received = []
    broker = Broker("fixture", received, True)
    monkeypatch.setattr(transport, "_PinnedMQTT", lambda *args: broker)
    monkeypatch.setattr(transport, "resolve", AsyncMock(return_value="192.0.2.1"))
    output = {"id": uuid4(), "kind": "mqtt", "trigger": "periodic", "endpoint": "mqtts://broker.example",
              "topic": "fixture", "qos": 0}
    result = await transport.deliver(output, b"{}", {}, uuid4(), uuid4(), uuid4())
    assert result == transport.Result("SUCCESS", "BEST_EFFORT")
    assert received[0][3:] == (0, False) and broker.calls == 0
    broker.acknowledge = False
    result = await transport.deliver(output, b"{}", {}, uuid4(), uuid4(), uuid4())
    assert result == transport.Result("FAILED", "BROKER_UNAVAILABLE")
    assert len(received) == 2
    result = await transport.deliver({**output, "trigger": "alarm"}, b"{}", {}, uuid4(), uuid4(), uuid4())
    assert result == transport.Result("FAILED", "INVALID_CONFIGURATION")
    assert len(received) == 2


def test_d02_deadband_only_suppresses_same_type_numeric_changes():
    base = dict(point_id="p", origin_id="o", epoch=1, quality="GOOD", freshness="FRESH", usable=True,
                reason=None, value=0.1, unit="C")
    assert not worker._outside_deadband([{**base, "value": 0.4}], [base], 0.3)
    assert worker._outside_deadband([{**base, "value": 0.401}], [base], 0.3)
    assert worker._outside_deadband([{**base, "value": -0.201}], [base], 0.3)
    for field, value in (("quality", "BAD"), ("freshness", "STALE"), ("epoch", 2), ("reason", "MISSING"),
                         ("unit", "K"), ("usable", False), ("value", 0), ("value", None)):
        assert worker._outside_deadband([{**base, field: value}], [base], 2)
    for old, new in ((False, True), (True, 1), ("X", "Y")):
        assert worker._outside_deadband([{**base, "value": new}], [{**base, "value": old}], 2)


def test_e05_rotate_http_one_time_response_and_admin_audit(admin_setup, monkeypatch):
    from factorix.transport.http.routers import integration_outputs as routes

    routes.router.register(admin_setup.client.app)
    oid = uuid4()
    path = f"/api/v1/integrations/outputs/{oid}/rotate-secret"
    now = datetime.now(UTC)
    destination = Output(
        id=oid, revision=2, state="PAUSED", name="Receiver", kind="webhook", endpoint=ENDPOINT, topic=None,
        scope={"report_ids": [str(uuid4())]}, point_ids=[], trigger="report", interval_ms=1000,
        qos=None, deadband=None, created_at=now, updated_at=now, last_success_at=None, last_error=None,
        failed=0, pending=0,
    )
    rotate = AsyncMock(return_value=(destination, SECRET))
    monkeypatch.setattr(routes.OutputService, "rotate_secret", rotate)
    client = admin_setup.client
    admin_setup.identity.update(role="VIEWER", is_admin=False)
    assert client.post(path, json={"revision": 1}).status_code == 403
    admin_setup.identity.update(role="ADMINISTRATOR", is_admin=True)
    assert client.post(path, json={"revision": True}).status_code == 422
    assert client.post(path, json={"revision": 1, "secret": "rejected"}).status_code == 422
    rotate.assert_not_awaited()
    response = client.post(path, json={"revision": 1})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json()["webhook_secret"] == SECRET
    summary = response.json()["output"]
    assert summary["live_failed"] == summary["live_pending"] == 0
    assert summary["last_live_success_at"] is None and summary["last_live_failure_at"] is None
    assert SECRET not in repr(response.json()["output"])
    rotate.assert_awaited_once_with(oid, 1)
    audit = admin_setup.audit.await_args.kwargs
    assert audit["event_type"] == "INTEGRATION_OUTPUT_SECRET_ROTATED" and audit["entity_id"] == oid
    assert audit["after"] == {"revision": 2, "state": "PAUSED"}
    assert SECRET not in repr(admin_setup.audit.await_args_list)


@pytest.mark.parametrize(("code", "expected"), [
    (transport.mqtt.CONNACK_REFUSED_NOT_AUTHORIZED, transport.Result("FAILED", "BROKER_REJECTED")),
    (transport.mqtt.CONNACK_REFUSED_BAD_USERNAME_PASSWORD, transport.Result("FAILED", "BROKER_REJECTED")),
    (transport.mqtt.CONNACK_REFUSED_IDENTIFIER_REJECTED, transport.Result("FAILED", "BROKER_REJECTED")),
    (transport.mqtt.CONNACK_REFUSED_SERVER_UNAVAILABLE, transport.Result("RETRY", "BROKER_UNAVAILABLE")),
])
def test_mqtt_connack_reason_survives_loop_error(monkeypatch, code, expected):
    class Refusing(Broker):
        def connect(self, *args, **kwargs):
            pass

        def loop(self, timeout):
            reason = transport.mqtt.convert_connack_rc_to_reason_code(code)
            self.on_connect(self, None, None, reason, None)
            return transport.mqtt.MQTT_ERR_CONN_REFUSED

    received = []
    monkeypatch.setattr(transport, "_PinnedMQTT", lambda *args: Refusing("fixture", received, False))
    target = transport.parse_endpoint("mqtt", "mqtts://broker.example")
    assert transport._mqtt(target, "192.0.2.1", "fixture", b"{}", uuid4(), {}) == expected
    assert not received


@pytest.mark.parametrize(("header", "expected"), [
    ("Fri, 02 Jan 2026 00:02:00 GMT", 120), ("Friday, 02-Jan-26 00:02:00 GMT", 120),
    ("Fri Jan  2 00:02:00 2026", 120), ("Fri, 02 Jan 2026 01:00:00 GMT", 300),
    ("Thu, 01 Jan 2026 23:59:00 GMT", 0), (" 0012 ", 12), ("0", 0), ("9999999", 300),
    ("not a date", None), ("3.5", None), ("-5", None), ("1" * 1000, None), (None, None),
])
def test_retry_after_supports_seconds_and_http_dates_with_existing_cap(monkeypatch, header, expected):
    stamp = datetime(2026, 1, 2, tzinfo=UTC).timestamp() + 0.25
    monkeypatch.setattr(transport, "time", SimpleNamespace(time=lambda: stamp))
    for code in (408, 429, 503):
        assert transport._http_status(code, header) == transport.Result("RETRY", "HTTP_RETRY", code, expected)
    assert transport._http_status(403, header) == transport.Result("FAILED", "HTTP_REJECTED", 403)
