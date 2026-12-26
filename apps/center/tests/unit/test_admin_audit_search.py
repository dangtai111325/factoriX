"""P09 audit privacy and search contract."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from factorix.platform import permissions as policy
from factorix.platform.errors import AppError
from factorix.transport.http.routers import audit


def test_summary_drops_free_text_nested_and_secret_values():
    value = {"role": "viewer", "enabled": True, "revision": 4, "password": "secret",
             "state": "SECRET", "status": "https://secret.example", "payload": {"enabled": True},
             "name": "secret", "count": True}
    assert audit.audit_summary(value) == {"role": "VIEWER", "enabled": True, "revision": 4}
    assert audit.audit_summary(["secret"]) is None


def test_audit_time_requires_timezone():
    assert audit._timestamp("2026-01-01T01:00:00+01:00") == datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(AppError):
        audit._timestamp("2026-01-01T00:00:00")


def test_role_and_audit_routes_are_denied_to_unprivileged_roles(monkeypatch):
    for key in ("FACTORIX_SECURITY_PROFILE", "FACTORIX_SCHEMA_MODE", "FACTORIX_LEGACY_SCHEMA_HEAD"):
        monkeypatch.delenv(key, raising=False)
    assert policy.permission_for_route("GET", "/api/v1/admin/roles") == policy.ADMIN_USERS
    assert policy.has_permission(policy.ADMINISTRATOR, policy.ADMIN_USERS)
    assert not policy.has_permission(policy.AUDITOR, policy.ADMIN_USERS)
    assert policy.has_permission(policy.AUDITOR, policy.AUDIT_READ)
    assert not policy.has_permission(policy.VIEWER, policy.AUDIT_READ)


def test_search_scopes_and_sanitizes_rows(monkeypatch):
    tenant, actor, event_id = uuid4(), uuid4(), uuid4()
    captured = {}
    async def fetch(_session, sql, params):
        captured.update(sql=sql, params=params)
        return [{"id": event_id, "occurred_at": datetime.now(timezone.utc), "correlation_id": "secret",
                 "before_json": {"password": "secret"}, "after_json": {"enabled": True, "token": "secret"}}]
    monkeypatch.setattr(audit, "fetch_all", fetch)
    monkeypatch.setattr(audit, "_ids", lambda _principal: (tenant, actor))
    result = asyncio.run(audit.audit_events(limit=50, severity=None, entity_type="signal", entity_id=None,
        actor_id=actor, event_type="SIGNAL_UPDATED", outcome="SUCCESS", from_time="2026-01-01T00:00:00Z",
        to_time="2026-02-01T00:00:00Z", cursor=None, principal={}, session=None))
    assert captured["params"]["tenant_id"] == tenant
    assert captured["params"]["actor_id"] == actor
    assert result["items"][0]["before_json"] is None
    assert result["items"][0]["after_json"] == {"enabled": True}
    assert result["items"][0]["correlation_id"] is None
