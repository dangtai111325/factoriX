"""No real network. Exercise transport and safety at the socket, receiver and worker boundaries."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import socket
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from factorix.application.integration_access import Grant, Scope
from factorix.application.integration_outputs import events, service, transport, worker
from factorix.application.integration_outputs.contracts import OutputInput
from factorix.platform.errors import AppError
from factorix.platform.security import encrypt_secret
from factorix.platform.settings import get_settings

INSTALLATION = uuid4()
TENANT = uuid4()
POINT = uuid4()
SCOPE = Scope(frozenset({"values.read"}), frozenset({Grant(INSTALLATION, "signal", POINT)}))
KEY = "synthetic-test-key"
OUTPUT = {
    "id": uuid4(),
    "tenant_id": TENANT,
    "installation_id": INSTALLATION,
    "revision": 1,
    "kind": "webhook",
    "endpoint": "https://receiver.example/events",
    "topic": None,
    "scope_json": SCOPE.to_dict(),
    "point_ids": [POINT],
    "trigger": "change",
    "interval_ms": 1000,
    "state": "ACTIVE",
}


def body(**updates):
    fields = dict(
        name="MES",
        kind="webhook",
        endpoint=OUTPUT["endpoint"],
        scope=SCOPE.to_dict(),
        point_ids=[POINT],
        trigger="periodic",
        interval_ms=1000,
    )
    return OutputInput(**{**fields, **updates})


def test_strict_configuration_never_reuses_keys_or_broad_grants():
    assert body().validated_scope(INSTALLATION) == SCOPE
    with pytest.raises(AppError):
        body(scope={**SCOPE.to_dict(), "permissions": ["signals.read"]}).validated_scope(INSTALLATION)
    with pytest.raises(ValidationError):
        body(point_ids=[POINT, POINT])
    with pytest.raises(ValidationError):
        body(username="a", password=KEY)
    mqtt = body(
        kind="mqtt",
        endpoint="mqtts://broker.example",
        topic=f"factorix/{INSTALLATION}/events",
        username="mqtt-user",
        password=KEY,
    )
    assert mqtt.validated_scope(INSTALLATION) == SCOPE
    assert KEY not in repr(mqtt)
    for topic in ("foo/#", "foo/+", "$SYS/metric"):
        with pytest.raises(ValidationError):
            body(kind="mqtt", endpoint="mqtts://broker.example", topic=topic)
    with pytest.raises(AppError):
        body(kind="mqtt", endpoint="mqtts://broker.example", topic="unrelated").validated_scope(INSTALLATION)


@pytest.mark.parametrize(
    "url",
    [
        "http://receiver.example",
        "https://user@receiver.example",
        "https://receiver.example/?secret=1",
        "https://receiver.example/#x",
        "https://receiver.example:0",
        "https://localhost",
        "https://127.0.0.1/x",
        "https://metadata.google.internal",
        "https://receiver.example/%2e",
        "https://receiver.example/../other",
    ],
)
@pytest.mark.asyncio
async def test_forbidden_targets_do_not_dial(monkeypatch, url):
    resolver = AsyncMock()
    monkeypatch.setenv("FACTORIX_INTEGRATION_EGRESS", "receiver.example:443=192.168.1.10")
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
    with pytest.raises(AppError):
        endpoint = transport.parse_endpoint("webhook", url)
        await transport.resolve(endpoint)
    resolver.assert_not_awaited()


@pytest.mark.asyncio
async def test_every_dns_answer_must_match_exact_policy(monkeypatch):
    target = transport.parse_endpoint("webhook", OUTPUT["endpoint"])
    resolver = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.1.2.3", 443))])
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
    monkeypatch.delenv("FACTORIX_INTEGRATION_EGRESS", raising=False)
    with pytest.raises(AppError):
        await transport.resolve(target)
    monkeypatch.setenv("FACTORIX_INTEGRATION_EGRESS", "receiver.example:443=10.1.2.3")
    assert await transport.resolve(target) == "10.1.2.3"
    resolver.return_value.append((socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.169.254", 443)))
    with pytest.raises(AppError):
        await transport.resolve(target)
    for ip in ("169.254.169.254", "127.0.0.1", "fd00:ec2::254", "::ffff:127.0.0.1", "10.1.0.0/16"):
        monkeypatch.setenv("FACTORIX_INTEGRATION_EGRESS", "receiver.example:443=" + ip)
        with pytest.raises(AppError):
            await transport.resolve(target)


def test_signature_retries_preserve_event_identity_and_sign_exact_bytes():
    event, delivery, attempt = uuid4(), uuid4(), uuid4()
    raw = json.dumps({"event_id": str(event), "value": "café"}, ensure_ascii=False).encode()
    headers = transport.webhook_headers(KEY, raw, event, delivery, attempt, 123)
    expected = hmac.new(KEY.encode(), b"123." + raw, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(headers["X-Factorix-Signature"], "v1=" + expected)
    other = transport.webhook_headers(KEY, raw, event, delivery, uuid4(), 124)
    assert headers["X-Factorix-Event-Id"] == other["X-Factorix-Event-Id"]
    assert headers["X-Factorix-Attempt-Id"] != other["X-Factorix-Attempt-Id"]
    assert headers["X-Factorix-Signature"] != other["X-Factorix-Signature"]
    for code in (302, 400, 401, 403, 410):
        assert transport._http_status(code).status == "FAILED"
    for code in (408, 429, 503):
        assert transport._http_status(code, "500").retry_after == 300
    assert transport._http_status(204).status == "SUCCESS"


@pytest.mark.asyncio
async def test_transport_does_not_serialize_exception_or_secret(monkeypatch):
    monkeypatch.setattr(transport, "resolve", AsyncMock(return_value="10.1.2.3"))
    wrapped = httpx.ConnectError("TLS handshake")
    wrapped.__context__ = ssl.SSLCertVerificationError(KEY)
    for exc in (ssl.SSLError(KEY), wrapped):
        monkeypatch.setattr(transport, "_webhook", AsyncMock(side_effect=exc))
        result = await transport.deliver(OUTPUT, b"{}", {"secret": KEY}, uuid4(), uuid4(), uuid4())
        assert result.status == "FAILED" and result.reason == "TLS_REJECTED" and KEY not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [ssl.SSLWantReadError, ssl.SSLWantWriteError])
async def test_tls_backpressure_survives_timeout_wrapping(monkeypatch, wait):
    monkeypatch.setattr(transport, "resolve", AsyncMock(return_value="10.1.2.3"))
    pending = wait(KEY)
    timeout = TimeoutError()
    timeout.__context__ = pending
    wrapped = httpx.ReadTimeout("receiver did not answer")
    wrapped.__cause__ = timeout
    for exc in (pending, timeout, wrapped):
        monkeypatch.setattr(transport, "_webhook", AsyncMock(side_effect=exc))
        result = await transport.deliver(OUTPUT, b"{}", {"secret": KEY}, uuid4(), uuid4(), uuid4())
        assert result.status == "RETRY" and result.reason == "TRANSPORT_UNAVAILABLE"
        assert KEY not in repr(result)


def test_paho_only_dials_pinned_address(monkeypatch):
    target = transport.parse_endpoint("mqtt", "mqtts://broker.example")
    client = transport._PinnedMQTT(target, "192.168.44.5", "test-output")
    dial = Mock()
    monkeypatch.setattr(socket, "create_connection", dial)
    client._create_socket_connection()
    dial.assert_called_once_with(("192.168.44.5", 8883), timeout=2.0)
    assert client._ssl_context.check_hostname and client._ssl_context.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.asyncio
async def test_rechecks_current_access_before_decrypting_payload(monkeypatch):
    key = get_settings().data_key
    delivery = dict(
        id=uuid4(),
        revision=1,
        test=False,
        lease_id=uuid4(),
        envelope=encrypt_secret(key, '{"event":"latest"}'),
        replay=False,
    )
    row = {
        "state": "ACTIVE",
        "revision": 1,
        "lease_id": delivery["lease_id"],
        "ciphertext": encrypt_secret(key, json.dumps({"secret": KEY})),
    }
    monkeypatch.setattr(worker, "fetch_one", AsyncMock(return_value=row))
    monkeypatch.setattr(worker, "execute", AsyncMock())
    check = AsyncMock(side_effect=AppError(403, "OUTPUT_SCOPE_CHANGED", "Missing access."))
    monkeypatch.setattr(worker, "read_points", check)
    with pytest.raises(AppError):
        await worker._prepare(object(), OUTPUT, delivery)
    check.assert_awaited_once()
    row["revision"] = 2
    with pytest.raises(AppError):
        await worker._prepare(object(), OUTPUT, delivery)
    assert check.await_count == 1


def test_change_trigger_ignores_age_but_delivers_quality_transitions():
    base = {
        "point_id": str(POINT),
        "origin_id": str(INSTALLATION),
        "epoch": 1,
        "quality": "GOOD",
        "freshness": "FRESH",
        "usable": True,
        "reason": None,
        "value": 80,
        "unit": "C",
    }

    def fingerprint(**change):
        sample = SimpleNamespace(model_dump=lambda **kw: {**base, **change})
        return worker._payload([sample])[1]

    assert fingerprint(age_ms=1) == fingerprint(age_ms=2)
    assert fingerprint(quality="BAD") != fingerprint()
    assert fingerprint(freshness="STALE") != fingerprint()
    assert worker.retry_delay(1, 200) == 200 and worker.retry_delay(20, 500) == 300


@pytest.mark.asyncio
async def test_replay_refuses_an_older_origin_epoch(monkeypatch):
    current = SimpleNamespace(point_id=str(POINT), origin_id=str(INSTALLATION), epoch=2)
    item = {"point_id": current.point_id, "origin_id": current.origin_id, "epoch": 1}
    raw = json.dumps({"items": [item], "replay": False})
    key = get_settings().data_key
    delivery = dict(
        id=uuid4(), revision=1, test=False, lease_id=uuid4(), envelope=encrypt_secret(key, raw), replay=True
    )
    row = {"state": "ACTIVE", "revision": 1, "lease_id": delivery["lease_id"], "ciphertext": None}
    monkeypatch.setattr(worker, "fetch_one", AsyncMock(return_value=row))
    monkeypatch.setattr(worker, "execute", AsyncMock())
    monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[current]))
    with pytest.raises(AppError) as exc:
        await worker._prepare(object(), OUTPUT, delivery)
    assert exc.value.code == "OUTPUT_SCOPE_CHANGED"
    current.epoch = 1
    data, _ = await worker._prepare(object(), OUTPUT, delivery)
    assert json.loads(data)["replay"] is True


@pytest.mark.asyncio
async def test_active_mqtt_input_wildcards_block_publish_before_network(monkeypatch):
    topic = f"factorix/{INSTALLATION}/events"
    filters = AsyncMock(return_value=[{"topic": "another/#"}, {"topic": None}])
    monkeypatch.setattr(service, "fetch_all", filters)
    await service.check_topic(object(), TENANT, topic)
    for sub in (topic, "factorix/+/events", "factorix/#", "#"):
        filters.return_value = [{"topic": sub}]
        with pytest.raises(AppError) as exc:
            await service.check_topic(object(), TENANT, topic)
        assert exc.value.code == "OUTPUT_TOPIC_CONFLICT"


def test_output_ca_is_scoped_and_invalid_paths_fail_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORIX_INTEGRATION_CA_FILE", str(tmp_path / "missing.pem"))
    with pytest.raises(ssl.SSLError):
        transport._tls_context()
    monkeypatch.setenv("FACTORIX_INTEGRATION_CA_FILE", "relative.crt")
    with pytest.raises(ssl.SSLError):
        transport._tls_context()
    monkeypatch.delenv("FACTORIX_INTEGRATION_CA_FILE")
    assert transport._tls_context().check_hostname


@pytest.mark.parametrize("trigger,key", [("alarm", "rule_ids"), ("report", "report_ids")])
def test_event_scope_requires_exact_source_ids_and_no_points(trigger, key):
    event_scope = {key: [str(POINT)]}
    assert body(trigger=trigger, point_ids=[], scope=event_scope).validated_scope(INSTALLATION) == event_scope
    for scope in ({key: []}, {key: [str(POINT)] * 2}, {key: ["*"]}, {**event_scope, "grants": []}):
        with pytest.raises(AppError):
            body(trigger=trigger, point_ids=[], scope=scope).validated_scope(INSTALLATION)
    with pytest.raises(AppError):
        body(trigger=trigger, scope=event_scope).validated_scope(INSTALLATION)


@pytest.mark.asyncio
async def test_report_events_refuse_embedded_results_and_inconsistent_status():
    event = dict(event="report.completed", run_id=str(uuid4()), template_id=str(uuid4()), version=1, status="COMPLETED")
    assert await events.enqueue_report(object(), TENANT, [], event) == 0
    for change in ({"value": KEY}, {"url": "https://example.invalid"}, {"status": "PARTIAL"}):
        with pytest.raises(ValidationError):
            await events.enqueue_report(object(), TENANT, [], {**event, **change})


@pytest.mark.asyncio
async def test_event_rechecks_current_authorization_before_delivery(monkeypatch):
    template = str(uuid4())
    output = {**OUTPUT, "trigger": "report", "scope_json": {"report_ids": [template]}}
    payload = {
        "origin_id": str(INSTALLATION),
        "template_id": template,
        "run_id": str(uuid4()),
        "version": 1,
        "status": "COMPLETED",
    }
    previous = AsyncMock(return_value=None)
    monkeypatch.setattr(events, "fetch_one", previous)
    with pytest.raises(AppError):
        await events.revalidate(object(), output, payload)
    previous.assert_awaited_once()
    previous.return_value = {"id": uuid4()}
    await events.revalidate(object(), output, payload)
    with pytest.raises(AppError):
        await events.revalidate(object(), output, {**payload, "origin_id": str(uuid4())})
    assert previous.await_count == 2
