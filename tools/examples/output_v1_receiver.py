"""Local webhook inbox exercise. No listener, network, deployed credentials or business writes."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from collections.abc import Iterable
from contextlib import closing
from uuid import uuid4

from tools.diagnostics.output_v1 import EXAMPLES, MAX_BODY, validate

_REQUIRED = {"content-type", "x-factorix-event-id", "x-factorix-timestamp", "x-factorix-signature"}


class InvalidMessage(ValueError):
    """Reject without echoing headers, values or credentials."""


class EventConflict(ValueError):
    """Quarantine this ID for reconciliation. Do not overwrite the original receipt."""


def open_inbox(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("""
        CREATE TABLE IF NOT EXISTS inbox(
            account TEXT NOT NULL, origin TEXT NOT NULL, event TEXT NOT NULL,
            original BLOB NOT NULL, fingerprint BLOB NOT NULL,
            PRIMARY KEY(account,origin,event)
        )
    """)
    return db


def receive(db: sqlite3.Connection, account: str, secret: str, headers: Iterable[tuple[str, str]], raw: bytes) -> str:
    """Use a dedicated connection. Account and secret come from trusted local route configuration."""
    if not account or not secret or not raw or len(raw) > MAX_BODY:
        raise InvalidMessage
    fields = {}
    for name, value in headers:
        name = name.lower()
        if name in _REQUIRED:
            if name in fields:
                raise InvalidMessage
            fields[name] = value
    if set(fields) != _REQUIRED or fields["content-type"].split(";", 1)[0].strip().lower() != "application/json":
        raise InvalidMessage
    stamp = fields["x-factorix-timestamp"]
    signature = fields["x-factorix-signature"]
    if not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(int(time.time()) - int(stamp)) > 60:
        raise InvalidMessage
    if not re.fullmatch(r"v1=[0-9a-f]{64}", signature):
        raise InvalidMessage
    expected = hmac.new(secret.encode(), stamp.encode("ascii") + b"." + raw, hashlib.sha256)
    if not hmac.compare_digest(signature, "v1=" + expected.hexdigest()):
        raise InvalidMessage

    # Validate authenticated bytes before using any payload field. The shared checker
    # can accept pre-upgrade alarm measurements without parsing them through float.
    try:
        message = validate(raw, allow_legacy_alarm_numbers=True)
    except (ValueError, TypeError, RecursionError):
        raise InvalidMessage from None
    if str(message.event_id) != fields["x-factorix-event-id"]:
        raise InvalidMessage
    if message.test:
        return "IGNORED_TEST"

    # Only the replay flag can change for a given business event. Retain the original
    # authenticated bytes and compare JSON content independently of whitespace and key order.
    content = json.loads(raw)
    del content["replay"]
    fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True, allow_nan=False).encode()).digest()
    key = (account, str(message.origin_id), str(message.event_id))
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("""
            INSERT INTO inbox(account,origin,event,original,fingerprint) VALUES(?,?,?,?,?)
            ON CONFLICT(account,origin,event) DO NOTHING
        """, (*key, raw, fingerprint))
        if not row.rowcount:
            previous = db.execute(
                "SELECT fingerprint FROM inbox WHERE account=? AND origin=? AND event=?", key
            ).fetchone()
            if not previous or previous[0] != fingerprint:
                raise EventConflict
        db.execute("COMMIT")
    except Exception:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    return "ACCEPTED" if row.rowcount else "DUPLICATE"


def demo() -> None:
    # Real signature producer, ephemeral key and fixture-only memory database.
    from factorix.application.integration_outputs.transport import webhook_headers
    from uuid import UUID

    example = json.loads(EXAMPLES.read_text(encoding="utf-8"))
    secret = secrets.token_urlsafe(32)
    delivery = uuid4()
    with closing(open_inbox(":memory:")) as db:
        for name, replay in (("change", False), ("change", False), ("change", True), ("test", False)):
            payload = {**example[name], "replay": replay}
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            headers = webhook_headers(
                secret, raw, UUID(payload["event_id"]), uuid4() if payload["test"] else delivery, uuid4(), int(time.time())
            )
            print(receive(db, "fixture-mes", secret, headers.items(), raw))
        print("Inbox rows", db.execute("SELECT count(*) FROM inbox").fetchone()[0])


if __name__ == "__main__":
    demo()
