"""Local Python receiver against the application's real v1 signer. No socket or shared state."""

import json
import secrets
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from factorix.application.integration_outputs.transport import webhook_headers
from tools.diagnostics.output_v1 import EXAMPLES, MAX_BODY
from tools.examples import output_v1_receiver as receiver

NOW = 1767323045
BODIES = json.loads(EXAMPLES.read_text(encoding="utf-8"))


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(receiver, "time", SimpleNamespace(time=lambda: NOW))
    return secrets.token_urlsafe(32)


def signed(key, payload, stamp=NOW):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    headers = webhook_headers(key, raw, UUID(payload["event_id"]), uuid4(), uuid4(), stamp)
    return list(headers.items()), raw


@pytest.mark.parametrize("scenario", BODIES)
def test_retry_and_replay_survive_restart_without_duplicate_effects(tmp_path, key, scenario):
    payload = BODIES[scenario]
    path = str(tmp_path / "test-inbox.sqlite")
    with closing(receiver.open_inbox(path)) as db:
        headers, raw = signed(key, payload, NOW - 60)
        result = receiver.receive(db, "warehouse", key, headers, raw)
        if payload["test"]:
            assert result == "IGNORED_TEST"
            assert db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0
            return
        assert result == "ACCEPTED"
    # Receiver committed but the response was lost. Restart with the same durable file.
    with closing(receiver.open_inbox(path)) as db:
        assert receiver.receive(db, "warehouse", key, *signed(key, payload, NOW + 60)) == "DUPLICATE"
        assert receiver.receive(db, "warehouse", key, *signed(key, {**payload, "replay": True})) == "DUPLICATE"
        assert db.execute("SELECT original FROM inbox").fetchall() == [(raw,)]
        assert receiver.receive(db, "other-workflow", key, headers, raw) == "ACCEPTED"


def test_same_event_changed_content_is_quarantined_and_transaction_closes(key):
    payload = {**BODIES["alarm"], "value": 9007199254740993}  # Queued by a previous release.
    with closing(receiver.open_inbox(":memory:")) as db:
        assert receiver.receive(db, "mes", key, *signed(key, payload)) == "ACCEPTED"
        assert receiver.receive(db, "mes", key, *signed(key, {**payload, "replay": True})) == "DUPLICATE"
        for changed in (9007199254740992, "9007199254740993", "0012"):
            with pytest.raises(receiver.EventConflict):
                receiver.receive(db, "mes", key, *signed(key, {**payload, "value": changed}))
            assert not db.in_transaction
        original = db.execute("SELECT original FROM inbox").fetchone()[0]
        assert json.loads(original)["value"] == 9007199254740993


def test_invalid_signature_time_identity_or_shape_never_reaches_inbox(key):
    payload = BODIES["periodic"]
    headers, raw = signed(key, payload)
    with closing(receiver.open_inbox(":memory:")) as db:
        for supplied, data in [
            (headers, raw + b" "), (headers, b"x" * (MAX_BODY + 1)), (headers, b""),
            (headers + [("x-factorix-timestamp", str(NOW))], raw),
            (headers + [("X-FACTORIX-SIGNATURE", "invalid")], raw),
            ([(k, str(uuid4()) if k == "X-Factorix-Event-Id" else v) for k, v in headers], raw),
            ([(k, v) for k, v in headers if k != "X-Factorix-Signature"], raw),
            signed(key, payload, NOW - 61), signed(key, payload, NOW + 61), signed(key + "-other", payload),
            signed(key, {**payload, "schema_version": 2}), signed(key, {**payload, "test": True}),
        ]:
            with pytest.raises(receiver.InvalidMessage):
                receiver.receive(db, "erp", key, supplied, data)
        assert db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0


def test_write_failure_never_returns_success(key):
    with closing(receiver.open_inbox(":memory:")) as db:
        db.execute("PRAGMA query_only=ON")
        with pytest.raises(sqlite3.OperationalError):
            receiver.receive(db, "mes", key, *signed(key, BODIES["report"]))
        assert db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0
