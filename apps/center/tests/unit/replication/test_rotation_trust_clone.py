"""Unit fixture contracts for credential rotation trust cloning and rejection."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Callable
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet

from factorix.application.fleet import service as fleet_svc
from factorix.modules.common import utcnow
from factorix.platform.errors import AppError


def _same_uuid(left: Any, right: Any) -> bool:
    try:
        return UUID(str(left)) == UUID(str(right))
    except (AttributeError, TypeError, ValueError):
        return False


class _RotationFixture:
    def __init__(self) -> None:
        self.tenant_id = uuid4()
        self.fleet_id = uuid4()
        self.origin_id = uuid4()
        self.origin_tenant_id = uuid4()
        self.credential_id = uuid4()
        self.trust_id = uuid4()
        self.data_key = Fernet.generate_key().decode("ascii")
        self.edge: dict[str, Any] = {
            "origin_installation_id": str(self.origin_id),
            "origin_tenant_id": str(self.origin_tenant_id),
            "label": "Stale Edge",
            "peer_endpoint": "https://stale-edge.invalid",
            "tls_fingerprint": "1" * 64,
            "enrollment_state": "CONFIRMED",
        }
        self.trust: list[dict[str, Any]] = [self._make_trust()]
        self.session = SimpleNamespace()
        self.order: list[str] = []
        self.mutations: list[tuple[str, dict[str, Any]]] = []
        self.lock_calls: list[dict[str, Any]] = []
        self.sync_calls: list[dict[str, Any]] = []
        self.audit_calls: list[dict[str, Any]] = []
        self.on_lock: Callable[[], None] | None = None

    def _make_trust(self) -> dict[str, Any]:
        return {
            "id": self.trust_id,
            "tenant_id": self.tenant_id,
            "fleet_installation_id": self.fleet_id,
            "direction": "CENTER_TO_EDGE",
            "peer_installation_id": self.origin_id,
            "peer_tenant_id": self.origin_tenant_id,
            "peer_role": "EDGE",
            "peer_label": "Stale Trust Edge",
            "peer_endpoint": "https://stale-trust.invalid",
            "peer_tls_fingerprint": "0" * 64,
            "credential_id": self.credential_id,
            "key_version": 4,
            "state": "ACTIVE",
            "rotation_state": "IDLE",
            "revoked_at": None,
            "expires_at": None,
            "scopes_json": ["replication"],
            "export_scope_json": {"mode": "ALL"},
            "live_transport": "LEGACY",
            "sync_paused": False,
            "local_paused": False,
            "center_paused": False,
            "security_suspended": False,
        }

    def _find_row(self, trust_id: Any) -> dict[str, Any] | None:
        return next((row for row in self.trust if _same_uuid(row.get("id"), trust_id)), None)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_get_edge(session: Any, *, tenant_id: UUID, fleet_id: UUID) -> dict[str, Any]:
            assert _same_uuid(tenant_id, self.tenant_id)
            assert _same_uuid(fleet_id, self.fleet_id)
            self.order.append("get_edge")
            return dict(self.edge)

        async def fake_lock(session: Any, *, tenant_id: UUID, origin_installation_id: Any) -> None:
            self.order.append("lock")
            self.lock_calls.append(
                {"tenant_id": tenant_id, "origin_installation_id": origin_installation_id}
            )
            if self.on_lock is not None:
                self.on_lock()

        async def fake_sync_tx(session: Any, lock_key: int | None = None) -> None:
            self.order.append("sync")
            self.sync_calls.append({"lock_key": lock_key})

        async def fake_fetch_one(session: Any, sql: str, params: dict[str, Any]) -> dict[str, Any]:
            self.order.append("fetch_one")
            assert "MAX(key_version)" in sql
            versions = [
                int(row.get("key_version") or 0)
                for row in self.trust
                if _same_uuid(row.get("tenant_id"), params["tid"])
                and _same_uuid(row.get("fleet_installation_id"), params["fid"])
            ]
            return {"max_ver": max(versions) if versions else None}

        async def fake_fetch_all(session: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
            self.order.append("fetch_all")
            assert "FROM peer_trust" in sql and "FOR UPDATE" in sql
            rows = [
                dict(row)
                for row in self.trust
                if _same_uuid(row.get("tenant_id"), params["tid"])
                and _same_uuid(row.get("fleet_installation_id"), params["fid"])
                and row.get("state") in {"ACTIVE", "ROTATING"}
            ]
            rows.sort(key=lambda row: str(row.get("id")))
            return rows

        async def fake_execute(session: Any, sql: str, params: dict[str, Any]) -> None:
            self.order.append("execute")
            self.mutations.append((sql, dict(params or {})))
            if "INSERT INTO peer_trust" in sql:
                self.trust.append(
                    {
                        "id": params["id"],
                        "tenant_id": params["tid"],
                        "fleet_installation_id": params["fid"],
                        "direction": "CENTER_TO_EDGE",
                        "peer_installation_id": params["oid"],
                        "peer_tenant_id": params["otid"],
                        "peer_role": "EDGE",
                        "peer_label": params["label"],
                        "peer_endpoint": params["ep"],
                        "peer_tls_fingerprint": params["fp"],
                        "credential_id": params["cid"],
                        "key_version": params["kver"],
                        "token_hash": params["th"],
                        "scopes_json": json.loads(params["scopes"]),
                        "export_scope_json": json.loads(params["scope"]),
                        "live_transport": params["transport"],
                        "sync_paused": params["sync_paused"],
                        "local_paused": params["local_paused"],
                        "center_paused": params["center_paused"],
                        "security_suspended": params["security_suspended"],
                        "state": "ACTIVE",
                        "rotation_state": "PENDING_DELIVERY",
                        "expires_at": None,
                        "revoked_at": None,
                        "created_at": params["now"],
                        "updated_at": params["now"],
                    }
                )
                return
            row = self._find_row(params.get("trust_id"))
            if row is None:
                return
            if "SET state = 'ROTATING'" in sql:
                if row.get("state") == "ACTIVE":
                    row["state"] = "ROTATING"
                    if row.get("expires_at") is None:
                        row["expires_at"] = params["exp"]
                    row["updated_at"] = params["now"]
                return
            if "pending_encrypted_token = :penc" in sql:
                if row.get("state") == "ROTATING":
                    row["rotation_state"] = "PENDING_DELIVERY"
                    row["pending_encrypted_token"] = params["penc"]
                    row["pending_credential_id"] = params["pcid"]
                    row["pending_key_version"] = params["pkver"]
                    row["updated_at"] = params["now"]
                return
            raise AssertionError(f"Unexpected execute SQL: {sql}")

        async def fake_audit(session: Any, **kwargs: Any) -> None:
            self.audit_calls.append(kwargs)

        monkeypatch.setattr(fleet_svc, "get_fleet_edge", fake_get_edge)
        monkeypatch.setattr(fleet_svc, "lock_replica_peer", fake_lock)
        monkeypatch.setattr(fleet_svc, "_sync_tx", fake_sync_tx)
        monkeypatch.setattr(fleet_svc, "fetch_one", fake_fetch_one)
        monkeypatch.setattr(fleet_svc, "fetch_all", fake_fetch_all)
        monkeypatch.setattr(fleet_svc, "execute", fake_execute)
        monkeypatch.setattr(fleet_svc, "audit", fake_audit)
        monkeypatch.setattr(
            fleet_svc,
            "get_settings",
            lambda: SimpleNamespace(data_key=self.data_key, data_dir="/tmp"),
        )

    async def rotate(self) -> dict[str, Any]:
        return await fleet_svc.rotate_fleet_credential(
            self.session,
            tenant_id=self.tenant_id,
            actor_id=uuid4(),
            fleet_id=self.fleet_id,
        )


@pytest.mark.asyncio
async def test_rotation_clones_current_scope_transport_pause_and_uses_fresh_edge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _RotationFixture()
    current_scope = {
        "mode": "SELECTED",
        "resource_ids": ["res-a", "res-b"],
        "denied_resource_ids": ["res-secret"],
        "denied_signal_ids": ["sig-secret"],
        "denied_field_paths": ["meta.private"],
        "custom_key": {"keep": True},
    }
    current_scopes = ["replication", "replica:read"]
    fx.trust[0].update(
        {
            "scopes_json": current_scopes,
            "export_scope_json": current_scope,
            "live_transport": "WSS_V1",
            "sync_paused": False,
            "local_paused": True,
            "center_paused": False,
            "security_suspended": True,
        }
    )
    fresh_edge = {
        "label": "Fresh Edge",
        "peer_endpoint": "https://fresh-edge.invalid:8443",
        "tls_fingerprint": "f" * 64,
    }
    fx.on_lock = lambda: fx.edge.update(fresh_edge)
    fx.install(monkeypatch)

    result = await fx.rotate()

    assert result["rotation_state"] == "PENDING_DELIVERY"
    assert result["key_version"] == 5
    assert fx.lock_calls == [
        {"tenant_id": fx.tenant_id, "origin_installation_id": str(fx.origin_id)}
    ]
    assert fx.sync_calls == [{"lock_key": 74200208}]
    assert fx.order[:4] == ["get_edge", "lock", "sync", "get_edge"]
    assert fx.order[4:6] == ["fetch_all", "fetch_one"]
    assert fx.order[6:] == ["execute", "execute", "execute"]
    assert fx.mutations[0][1]["trust_id"] == fx.trust_id
    assert fx.mutations[1][1]["trust_id"] == fx.trust_id
    assert "WHERE id = :trust_id" in fx.mutations[0][0]
    assert "WHERE id = :trust_id" in fx.mutations[1][0]

    assert len(fx.trust) == 2
    expected_credential = UUID(result["credential_id"])
    old_row = next(row for row in fx.trust if _same_uuid(row["id"], fx.trust_id))
    new_row = next(row for row in fx.trust if _same_uuid(row["credential_id"], expected_credential))
    assert old_row["state"] == "ROTATING"
    assert old_row["rotation_state"] == "PENDING_DELIVERY"
    assert _same_uuid(old_row["pending_credential_id"], expected_credential)
    assert old_row["pending_key_version"] == 5
    assert old_row["expires_at"] == result["overlap_expires_at"]

    assert new_row["state"] == "ACTIVE"
    assert new_row["rotation_state"] == "PENDING_DELIVERY"
    assert new_row["key_version"] == 5
    assert _same_uuid(new_row["peer_installation_id"], fx.origin_id)
    assert _same_uuid(new_row["peer_tenant_id"], fx.origin_tenant_id)
    assert new_row["peer_label"] == "Fresh Edge"
    assert new_row["peer_endpoint"] == "https://fresh-edge.invalid:8443"
    assert new_row["peer_tls_fingerprint"] == "f" * 64
    assert new_row["scopes_json"] == current_scopes
    assert new_row["export_scope_json"] == current_scope
    assert new_row["live_transport"] == "WSS_V1"
    assert new_row["local_paused"] is True
    assert new_row["center_paused"] is False
    assert new_row["security_suspended"] is True
    assert new_row["sync_paused"] is True
    assert new_row["expires_at"] is None
    assert new_row["revoked_at"] is None
    assert len(fx.audit_calls) == 1
    assert fx.audit_calls[0]["event_type"] == "FLEET_CREDENTIAL_ROTATED"


@pytest.mark.asyncio
async def test_rotation_preserves_legacy_transport_scope_and_single_pause_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _RotationFixture()
    fx.trust[0].update(
        {
            "scopes_json": ["replication"],
            "export_scope_json": {"mode": "ALL"},
            "live_transport": "LEGACY",
            "sync_paused": True,
            "local_paused": False,
            "center_paused": False,
            "security_suspended": False,
        }
    )
    fx.install(monkeypatch)

    result = await fx.rotate()

    new_row = next(
        row for row in fx.trust if _same_uuid(row["credential_id"], UUID(result["credential_id"]))
    )
    assert new_row["live_transport"] == "LEGACY"
    assert new_row["scopes_json"] == ["replication"]
    assert new_row["export_scope_json"] == {"mode": "ALL"}
    assert "resource_ids" not in new_row["export_scope_json"]
    assert new_row["sync_paused"] is True
    assert new_row["local_paused"] is False
    assert new_row["center_paused"] is False
    assert new_row["security_suspended"] is False


def _mutate_invalid_case(fx: _RotationFixture, case: str) -> None:
    row = fx.trust[0]
    if case == "missing":
        fx.trust.clear()
    elif case == "ambiguous":
        second = fx._make_trust()
        second["id"] = uuid4()
        second["credential_id"] = uuid4()
        fx.trust.append(second)
    elif case == "rotating":
        row["state"] = "ROTATING"
    elif case == "revoked_at":
        row["revoked_at"] = utcnow()
    elif case == "expired":
        row["expires_at"] = utcnow() - timedelta(minutes=1)
    elif case == "peer_identity":
        row["peer_installation_id"] = uuid4()
    elif case == "peer_tenant":
        row["peer_tenant_id"] = uuid4()
    elif case == "wrong_direction":
        row["direction"] = "EDGE_TO_CENTER"
    elif case == "wrong_role":
        row["peer_role"] = "CENTER"
    elif case == "invalid_transport":
        row["live_transport"] = "WSS_V2"
    elif case == "missing_transport":
        row.pop("live_transport")
    elif case == "empty_scopes":
        row["scopes_json"] = []
    elif case == "invalid_scopes":
        row["scopes_json"] = ["replication", 7]
    elif case == "invalid_scope_mode":
        row["export_scope_json"] = {"mode": "PARTIAL"}
    elif case == "invalid_scope_list":
        row["export_scope_json"] = {"mode": "SELECTED", "resource_ids": "res-a"}
    elif case == "invalid_scope_json":
        row["export_scope_json"] = "{broken"
    elif case == "invalid_pause_flag":
        row["local_paused"] = "yes"
    else:  # pragma: no cover - protects the case table
        raise AssertionError(f"Unknown case: {case}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("missing", "CURRENT_PEER_MISSING"),
        ("ambiguous", "CURRENT_PEER_AMBIGUOUS"),
        ("rotating", "ROTATION_IN_PROGRESS"),
        ("revoked_at", "CURRENT_PEER_INVALID"),
        ("expired", "CURRENT_PEER_INVALID"),
        ("peer_identity", "CURRENT_PEER_INVALID"),
        ("peer_tenant", "CURRENT_PEER_INVALID"),
        ("wrong_direction", "CURRENT_PEER_INVALID"),
        ("wrong_role", "CURRENT_PEER_INVALID"),
        ("invalid_transport", "CURRENT_PEER_INVALID"),
        ("missing_transport", "CURRENT_PEER_INVALID"),
        ("empty_scopes", "CURRENT_PEER_INVALID"),
        ("invalid_scopes", "CURRENT_PEER_INVALID"),
        ("invalid_scope_mode", "CURRENT_PEER_INVALID"),
        ("invalid_scope_list", "CURRENT_PEER_INVALID"),
        ("invalid_scope_json", "CURRENT_PEER_INVALID"),
        ("invalid_pause_flag", "CURRENT_PEER_INVALID"),
    ],
)
async def test_rotation_rejects_missing_ambiguous_or_invalid_current_peer(
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    expected_code: str,
) -> None:
    fx = _RotationFixture()
    _mutate_invalid_case(fx, case)
    initial_trust = [dict(row) for row in fx.trust]
    fx.install(monkeypatch)

    with pytest.raises(AppError) as exc:
        await fx.rotate()

    assert exc.value.status == 409
    assert exc.value.code == expected_code
    assert fx.mutations == []
    assert fx.trust == initial_trust


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("edge_revoked", "EDGE_REVOKED"),
        ("edge_identity_changed", "CURRENT_PEER_INVALID"),
    ],
)
async def test_rotation_rejects_edge_revoked_or_identity_changed_after_lock(
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    expected_code: str,
) -> None:
    fx = _RotationFixture()
    if case == "edge_revoked":
        fx.on_lock = lambda: fx.edge.update({"enrollment_state": "REVOKED"})
    else:
        fx.on_lock = lambda: fx.edge.update({"origin_installation_id": str(uuid4())})
    initial_trust = [dict(row) for row in fx.trust]
    fx.install(monkeypatch)

    with pytest.raises(AppError) as exc:
        await fx.rotate()

    assert exc.value.status == 409
    assert exc.value.code == expected_code
    assert fx.mutations == []
    assert fx.trust == initial_trust
    assert fx.order[:4] == ["get_edge", "lock", "sync", "get_edge"]
