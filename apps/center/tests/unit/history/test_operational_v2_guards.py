"""Offline pilot guardrails. No external database or live configuration."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.data_api import history
from factorix.modules.history_repository import TDengineHistoryRepository, _parse_cursor
from factorix.platform.errors import AppError
from factorix.platform.operational_v2 import (
    KEY_LENGTH, OfflineOperationalV2, PilotError, _check_schema, event_key, observation, parse_key, snapshot,
)
from tools.diagnostics import operational_v2 as cli


START = datetime(2026, 12, 28, 4, 20, 59, 999999, tzinfo=timezone.utc)
SIGNAL, TENANT, ASSET = uuid4(), uuid4(), uuid4()


def test_canonical_uid_is_preserved_at_utf8_limit_and_across_epochs():
    long = "𝄞" * 256
    key = event_key(2, long)
    assert len(key) == KEY_LENGTH and parse_key(key) == key
    assert event_key(1, long) < key
    assert event_key(2, "X" * 64 + "A") < event_key(2, "X" * 64 + "B")
    assert event_key(2, "code") != event_key(2, "code ")
    assert parse_key(event_key(2, "rate/'|β")) == event_key(2, "rate/'|β")
    for invalid in ("", "x" * 257, "null\x00", "line\n", "\r", "\ud800"):
        with pytest.raises(PilotError):
            event_key(1, invalid)
    for invalid in (0, True, -1, 2**63):
        with pytest.raises(PilotError):
            event_key(invalid, "valid")
    with pytest.raises(PilotError, match="SCHEMA_MISMATCH"):
        _check_schema("int64", [{"field": "ts"}, {"field": "val"}])


def test_snapshot_is_idempotent_but_rejects_conflicting_identity_or_route():
    row = observation(dict(signal_id=SIGNAL, resource_id=ASSET, value_type="int64", event_time=START,
                           value=2**53 + 1, data_epoch=2, event_uid="sample"))
    assert snapshot([row, row], SIGNAL).checksum == snapshot([row], SIGNAL).checksum
    for change in (dict(ts=START + timedelta(microseconds=1)), dict(val=5), dict(source_seq=8)):
        with pytest.raises(PilotError, match="UID_CONFLICT"):
            snapshot([row, {**row, **change}], SIGNAL)
    with pytest.raises(PilotError, match="TAG_MISMATCH"):
        snapshot([row, dict(row, event_uid="other", resource_id=str(uuid4()))], SIGNAL)
    with pytest.raises(PilotError, match="STORED_KEY_MISMATCH"):
        snapshot([dict(row, op_key="truncated")], SIGNAL)


def test_cursor_layout_cannot_cross_into_legacy_and_keeps_uid_within_limit():
    request = history.HistoryRequest.model_validate({
        "series": [{"point_id": str(SIGNAL), "mode": "operational"}], "limit": 1,
        "from": START, "to": START + timedelta(minutes=1),
    })
    uid = "𝄞" * 256
    binding = "a" * 64
    token = history._cursor(binding, START, uid=uid)
    assert len(token) <= 2048
    assert history._resume(binding, token, request, composite=True) == (START, uid)
    with pytest.raises(AppError):
        history._resume(binding, token, request)
    with pytest.raises(AppError):
        history._resume(binding, history._cursor(binding, START), request, composite=True)
    with pytest.raises(AppError):
        history._resume("different", token, request, composite=True)
    with pytest.raises(AppError):
        _parse_cursor(START.isoformat() + "|ambiguous", composite=True)


@pytest.mark.asyncio
async def test_normal_client_cannot_be_switched_by_runtime_environment(monkeypatch):
    monkeypatch.setenv("FACTORIX_OFFLINE_TDENGINE_DSN", "invalid")
    client = SimpleNamespace(config=SimpleNamespace(db_prefix="fx_t_"), query_rows=AsyncMock(return_value=[]))
    assert not TDengineHistoryRepository(client).operational_v2
    pilot = OfflineOperationalV2(client, TENANT)
    assert TDengineHistoryRepository(pilot).operational_v2
    with pytest.raises(PilotError):
        await pilot.query_rows("SELECT * FROM legacy")
    with pytest.raises(PilotError):
        await TDengineHistoryRepository(pilot).query_raw(
            uuid4(), signal_id=SIGNAL, start=START, end=START + timedelta(seconds=1),
            limit=1, active_epoch=1, value_type="int64", strict_epoch=True,
        )
    client.query_rows.assert_not_awaited()


def test_offline_cli_defaults_to_inventory_and_ignores_application_connection(monkeypatch, capsys):
    args = ["--tenant", str(TENANT), "--signal", str(SIGNAL), "--type", "int64"]
    monkeypatch.delenv("FACTORIX_OFFLINE_TDENGINE_DSN", raising=False)
    monkeypatch.setenv("FACTORIX_TDENGINE_DSN", "synthetic-unused")
    assert cli.arguments(args).copy is None
    assert cli.main(args) == 2
    assert "OFFLINE_DSN_REQUIRED" in capsys.readouterr().err
    for extra in (["--copy", "0" * 64], ["--copy", "0" * 64, "--confirm-offline-tenant", str(uuid4())],
                  ["--copy", "invalid", "--confirm-offline-tenant", str(TENANT)]):
        with pytest.raises(SystemExit):
            cli.arguments(args + extra)


def test_parallel_copy_is_refused_before_any_connection(capsys):
    fcntl = pytest.importorskip("fcntl")
    with open(cli.__file__, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        args = ["--tenant", str(TENANT), "--signal", str(SIGNAL), "--type", "int64", "--copy", "0" * 64,
                "--confirm-offline-tenant", str(TENANT)]
        assert cli.main(args) == 2
    assert "COPY_LOCK_UNAVAILABLE" in capsys.readouterr().err
