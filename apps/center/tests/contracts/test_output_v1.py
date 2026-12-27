"""Golden receiver examples must match the application right before encryption, including JSON types."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from pydantic import ValidationError

from factorix.application.data_api.contracts_v1 import AvailableItem
from factorix.application.integration_outputs import events, service, worker
from factorix.application.integration_outputs.wire_v1 import MAX_BODY, AlarmEvent
from tools.diagnostics.output_v1 import EXAMPLES, SCHEMA, main, schema, validate

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def uid(number: int) -> UUID:
    return UUID(f"11111111-2222-4333-8444-{number:012d}")


def sample(point: int, value, **updates) -> AvailableItem:
    fields = dict(
        point_id=str(uid(point)), origin_id=str(uid(1)), status="OK",
        epoch=2, version=17, sample_id="sample-17", value=value, unit="°C", quality="GOOD",
        freshness="FRESH", acquired_at=NOW - timedelta(milliseconds=250), served_at=NOW,
        age_basis="acquired_at", age_ms=250, usable=True, reason=None,
    )
    return AvailableItem(**{**fields, **updates})


async def generated(monkeypatch) -> dict[str, str]:
    """Capture the actual raw Latest, Test, Alarm and Report insert bodies. No SQL, DNS or delivery."""
    output = dict(installation_id=uid(1), tenant_id=uid(2), id=uid(3), revision=1)
    raw = {}

    def insert(session, statement, params):
        if "envelope" not in params:
            return None  # No synthetic test in progress.
        raw[key] = params["envelope"]
        return dict(
            id=params["id"], event_id=params["event"], output_id=params["output"], revision=1,
            test=params.get("test", False), replay=False, status="PENDING", attempts=0, last_error=None,
            created_at=NOW, updated_at=NOW, expires_at=NOW + timedelta(days=1), next_attempt_at=NOW,
        )

    for module in (service, events):
        monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(data_key=None))
        monkeypatch.setattr(module, "encrypt_secret", lambda _, text: text)
        monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda tz: NOW))
        monkeypatch.setattr(module, "fetch_one", AsyncMock(side_effect=insert))
    monkeypatch.setattr(events, "fetch_all", AsyncMock(return_value=[output]))

    snapshots = {
        "periodic": [sample(10, 24.5)],
        "change": [sample(11, 9007199254740993, unit="pcs"), sample(12, "0012", unit=None)],
        "unusable": [
            sample(10, 21.25, acquired_at=NOW - timedelta(seconds=90), age_ms=90000, usable=False,
                   freshness="STALE", reason="NO_FRESH_ACQUISITION"),
            sample(13, None, acquired_at=None, version=None, sample_id=None, age_ms=None, age_basis=None,
                   usable=False, freshness="NO_DATA", quality="BAD", reason="NO_DATA"),
        ],
    }
    for index, (key, points) in enumerate(snapshots.items()):
        monkeypatch.setattr(service, "uuid4", lambda: uid(100 + index))
        body, _ = worker._payload(points)
        await service.enqueue(None, output, body)
    key = "test"
    monkeypatch.setattr(service, "uuid4", lambda: uid(103))
    monkeypatch.setattr(service, "resolve", AsyncMock())
    monkeypatch.setattr(service.OutputService, "lock", AsyncMock(return_value={
        **output, "kind": "webhook", "state": "DRAFT", "endpoint": "https://fixture.invalid/test",
    }))
    await service.OutputService(None, uid(2), uid(1)).test(uid(3))

    for index, key in enumerate(("alarm", "alarm_ack")):
        await events.enqueue_event(None, uid(2), [uid(3)], dict(
            type="alarm.transition", event_id=uid(104 + index), origin_id=uid(1), origin_epoch=2,
            rule_id=uid(14), rule_revision=4, incident_id=uid(15), sequence=28 + index,
            transition="ACTIVATE" if index == 0 else "ACK", occurred_at=NOW + timedelta(seconds=index),
            severity="HIGH", quality="GOOD", source_kind="signal", source_id=uid(11), value=9007199254740993,
        ))
    for index, (key, status) in enumerate((("report", "COMPLETED"), ("partial", "PARTIAL"))):
        await events.enqueue_report(None, uid(2), [uid(3)], dict(
            event="report." + status.lower(), run_id=uid(106 + index), template_id=uid(16), status=status, version=1,
        ))
    return raw


@pytest.mark.asyncio
async def test_checked_in_examples_match_actual_producer_bytes(monkeypatch):
    expected = json.loads(EXAMPLES.read_text(encoding="utf-8"))
    actual = await generated(monkeypatch)
    assert actual.keys() == expected.keys()
    for key, body in actual.items():
        assert body == json.dumps(expected[key], ensure_ascii=False, separators=(",", ":")), key
        message = validate(body.encode())
        assert str(message.event_id) == expected[key]["event_id"]
    assert json.loads(SCHEMA.read_text(encoding="utf-8")) == schema()
    assert main(["--check"]) == 0


@pytest.mark.parametrize("value", [
    None, False, True, 0, 1.5, "0012", "9007199254740993", 2**53 - 1, 1 - 2**53, 2**53, -(2**53), 2**64 - 1, -(2**63),
])
def test_alarm_and_latest_have_the_same_measurement_types(value):
    fixture = json.loads(EXAMPLES.read_text(encoding="utf-8"))["alarm"]
    source = {key: fixture[key] for key in AlarmEvent.model_fields}
    alarm = AlarmEvent(**{**source, "value": value}).model_dump(mode="json")["value"]
    latest = sample(10, value).model_dump(mode="json")["value"]
    expected = str(value) if type(value) is int and abs(value) >= 2**53 else value
    assert json.dumps(alarm) == json.dumps(latest) == json.dumps(expected)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {}, []])
def test_invalid_alarm_values_still_fail_closed(value):
    fixture = json.loads(EXAMPLES.read_text(encoding="utf-8"))["alarm"]
    source = {key: fixture[key] for key in AlarmEvent.model_fields}
    with pytest.raises(ValidationError):
        AlarmEvent(**{**source, "value": value})


@pytest.mark.parametrize(("name", "patch"), [
    ("alarm", {"value": 2**53}), ("alarm", {"note": "private"}), ("alarm", {"sequence": "28"}),
    ("alarm", {"occurred_at": "123456789"}),
    ("alarm", {"schema_version": True}), ("test", {"replay": True}), ("test", {"test": 1}),
    ("report", {"status": "PARTIAL"}), ("partial", {"event_id": str(uid(300))}),
    ("partial", {"url": "https://fixture.invalid"}), ("periodic", {"schema_version": 2}),
    ("periodic", {"items": []}), ("change", {"event": "other"}),
])
def test_check_rejects_invalid_bodies(name, patch):
    fixture = json.loads(EXAMPLES.read_text(encoding="utf-8"))[name]
    with pytest.raises(ValueError):
        validate(json.dumps({**fixture, **patch}).encode())


def test_check_rejects_invalid_items_and_preserves_replay_identity():
    obj = json.loads(EXAMPLES.read_text(encoding="utf-8"))["periodic"]
    assert validate(json.dumps({**obj, "replay": True}).encode()).event_id == UUID(obj["event_id"])
    for items in [obj["items"] * 2, [{**obj["items"][0], "value": {"nested": [9007199254740993]}}]]:
        with pytest.raises(ValueError):
            validate(json.dumps({**obj, "items": items}).encode())
    with pytest.raises(ValueError):
        validate(b'{"test":false,' + json.dumps(obj).encode()[1:])


@pytest.mark.asyncio
async def test_previously_queued_alarm_is_not_retyped_on_retry_or_manual_replay(monkeypatch):
    legacy = json.loads(EXAMPLES.read_text(encoding="utf-8"))["alarm"]
    legacy["value"] = 9007199254740993
    body = json.dumps(legacy, separators=(",", ":"))
    output = dict(tenant_id=uid(2), id=uid(3), installation_id=uid(1), trigger="alarm", kind="webhook")
    delivery = dict(id=uid(4), revision=1, test=False, lease_id=uid(5), envelope=body, replay=False)
    current = dict(state="ACTIVE", revision=1, lease_id=uid(5), ciphertext=None)
    monkeypatch.setattr(worker, "fetch_one", AsyncMock(return_value=current))
    monkeypatch.setattr(worker, "execute", AsyncMock())
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(data_key=None))
    monkeypatch.setattr(worker, "decrypt_secret", lambda _, text: text)
    monkeypatch.setattr(events, "revalidate", AsyncMock())
    assert (await worker._prepare(None, output, delivery))[0] == body.encode()
    replay = await worker._prepare(None, output, {**delivery, "replay": True})
    assert json.loads(replay[0]) == {**legacy, "replay": True}
    assert events.revalidate.await_count == 2


def test_checker_limits_input_and_never_echoes_it(monkeypatch, capsys):
    for data in (b'{"password":"sensitive"}', b"sensitive" * MAX_BODY, b"\xff"):
        stream = BytesIO(data)
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stream))
        assert main([]) == 2
        assert stream.tell() <= MAX_BODY + 1
        out, err = capsys.readouterr()
        assert not out and "sensitive" not in err
