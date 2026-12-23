"""Unit contracts for peer-scoped serialization across permission mutation paths."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.fleet import service as fleet_svc
from factorix.application.replication import catalog_import, delivery, live_cutover, peer_lock, policy
from factorix.application.replication.catalog_export import canonical_hash
from factorix.modules.common import utcnow


class _FakePgSession:
    def __init__(self, dialect="postgresql"):
        self.dialect = dialect
        self.calls = []

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name=self.dialect))

    async def execute(self, statement, params=None):
        self.calls.append((str(getattr(statement, "text", statement)), params))
        return None


@pytest.mark.asyncio
async def test_replica_peer_lock_scope_and_exact_advisory_sql():
    tenant, origin = uuid4(), uuid4()
    expected = f"factorix:replica-peer:v1:{tenant}:{origin}"
    assert peer_lock.replica_peer_lock_scope(tenant, origin) == expected
    session = _FakePgSession()
    await peer_lock.lock_replica_peer(session, tenant_id=tenant, origin_installation_id=origin)
    assert len(session.calls) == 1
    sql, params = session.calls[0]
    assert "pg_advisory_xact_lock(hashtextextended(:scope, 0))" in sql
    assert params == {"scope": expected}
    non_pg = _FakePgSession("sqlite")
    await peer_lock.lock_replica_peer(non_pg, tenant_id=tenant, origin_installation_id=origin)
    assert non_pg.calls == []


@pytest.mark.asyncio
async def test_live_snapshot_activation_locks_peer_but_regular_frames_do_not(monkeypatch):
    order = []
    lock_mock = AsyncMock(side_effect=lambda *a, **k: order.append("lock"))
    async def fetch(_session, sql, params):
        if "FROM fleet_installations" in sql:
            assert "FOR SHARE" in sql
            order.append("fleet")
            return {"id": params["fid"]}
        assert "fleet_installation_id=:fid" in sql
        order.append("trust-write" if "FOR UPDATE" in sql else "trust-share")
        return {"live_transport": "WSS_V1"}

    fetch_mock = AsyncMock(side_effect=fetch)
    execute_mock = AsyncMock(side_effect=lambda *a, **k: order.append("execute"))
    monkeypatch.setattr(live_cutover, "lock_replica_peer", lock_mock)
    monkeypatch.setattr(live_cutover, "fetch_one", fetch_mock)
    monkeypatch.setattr(live_cutover, "execute", execute_mock)
    peer = {
        "peer_trust_id": uuid4(),
        "tenant_id": uuid4(),
        "origin_installation_id": uuid4(),
        "origin_tenant_id": uuid4(),
        "key_version": 1,
        "fleet_installation_id": uuid4(),
    }
    session = SimpleNamespace()

    await live_cutover.authorize_transport(session, peer, snapshot=False)
    assert lock_mock.await_count == 0
    assert order == ["fleet", "trust-share"]

    order.clear()
    await live_cutover.authorize_transport(session, peer, snapshot=True)
    assert order == ["lock", "fleet", "trust-write", "execute"]
    lock_mock.assert_awaited_once_with(
        session,
        tenant_id=peer["tenant_id"],
        origin_installation_id=peer["origin_installation_id"],
    )


@pytest.mark.asyncio
async def test_policy_mutations_take_peer_lock(monkeypatch):
    tenant, origin, fleet = uuid4(), uuid4(), uuid4()
    session = _FakePgSession("sqlite")
    lock_mock = AsyncMock()
    monkeypatch.setattr(policy, "lock_replica_peer", lock_mock)
    monkeypatch.setattr(
        policy,
        "fetch_one",
        AsyncMock(side_effect=[{"id": fleet, "origin_installation_id": str(origin), "desired_policy_revision": 1},
                               {"origin_tenant_id": uuid4(), "id": None, "revision": None, "rules_json": None,
                                "desired_policy_revision": 1, "applied_policy_revision": 0},
                               {"desired_policy_revision": 1, "applied_policy_revision": 0}]),
    )
    monkeypatch.setattr(policy, "execute", AsyncMock())
    monkeypatch.setattr(policy, "audit", AsyncMock())
    monkeypatch.setattr(policy, "get_edge_policy", AsyncMock(return_value={"revision": 1}))

    await policy.save_desired_policy(
        session,
        tenant_id=tenant,
        actor_id=uuid4(),
        fleet_id=fleet,
        expected_revision=1,
        default_mode="LATEST",
        rules=[],
    )
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=origin)

    lock_mock.reset_mock()
    await policy.apply_policy_ack_from_edge(
        session,
        peer={"tenant_id": tenant, "origin_installation_id": origin, "fleet_installation_id": fleet},
        body={"applied_revision": 1},
    )
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=origin)


@pytest.mark.asyncio
async def test_catalog_snapshot_and_retirement_deltas_take_peer_lock(monkeypatch):
    tenant, origin, origin_tenant = uuid4(), uuid4(), uuid4()
    peer = {"tenant_id": tenant, "origin_installation_id": origin, "origin_tenant_id": origin_tenant}
    lock_mock = AsyncMock()
    monkeypatch.setattr(catalog_import, "lock_replica_peer", lock_mock)
    monkeypatch.setattr(catalog_import, "_sync_tx", AsyncMock())
    monkeypatch.setattr(catalog_import, "execute", AsyncMock())

    monkeypatch.setattr(catalog_import, "fetch_one", AsyncMock(return_value={"applied_revision": 1}))
    result = await catalog_import.ingest_catalog_deltas(
        None,
        peer=peer,
        body={"from_revision": 1, "to_revision": 1, "changes": []},
    )
    assert result["status"] == "DUPLICATE_APPLIED"
    lock_mock.assert_awaited_once_with(None, tenant_id=tenant, origin_installation_id=origin)

    lock_mock.reset_mock()
    monkeypatch.setattr(
        catalog_import,
        "fetch_one",
        AsyncMock(side_effect=[None, None, {"staged_chunks": 0, "matching_chunks": 0}]),
    )
    payload = {}
    manifest = {
        "snapshot_id": str(uuid4()),
        "chunk_count": 1,
        "catalog_revision": 1,
        "origin_installation_id": str(origin),
        "origin_tenant_id": str(origin_tenant),
    }
    result = await catalog_import.ingest_catalog_snapshot_chunk(
        None,
        peer=peer,
        body={
            "manifest": manifest,
            "chunk_index": 0,
            "chunk_hash": canonical_hash(payload),
            "payload": payload,
        },
    )
    assert result["status"] == "STAGED"
    lock_mock.assert_awaited_once_with(None, tenant_id=tenant, origin_installation_id=origin)


@pytest.mark.asyncio
async def test_fleet_revoke_rotation_confirm_pairing_and_pause_take_peer_lock(monkeypatch):
    tenant, origin, origin_tenant, fleet, cred = (uuid4() for _ in range(5))
    session = SimpleNamespace()
    lock_mock = AsyncMock()
    sync_mock = AsyncMock()
    execute_mock = AsyncMock()
    monkeypatch.setattr(fleet_svc, "lock_replica_peer", lock_mock)
    monkeypatch.setattr(fleet_svc, "_sync_tx", sync_mock)
    monkeypatch.setattr(fleet_svc, "execute", execute_mock)
    monkeypatch.setattr(fleet_svc, "audit", AsyncMock())

    edge = {
        "id": str(fleet),
        "origin_installation_id": str(origin),
        "origin_tenant_id": str(origin_tenant),
        "label": "Edge fixture",
        "peer_endpoint": "https://edge.invalid",
        "tls_fingerprint": "a" * 64,
        "software_version": "1.0",
        "enrollment_state": "CONFIRMED",
    }
    monkeypatch.setattr(fleet_svc, "get_fleet_edge", AsyncMock(return_value=edge))
    await fleet_svc.revoke_fleet_edge(session, tenant_id=tenant, actor_id=uuid4(), fleet_id=fleet)
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=str(origin))

    lock_mock.reset_mock()
    trust_id = uuid4()
    monkeypatch.setattr(fleet_svc, "fetch_one", AsyncMock(return_value={"max_ver": 1}))
    monkeypatch.setattr(
        fleet_svc,
        "fetch_all",
        AsyncMock(
            return_value=[
                {
                    "id": trust_id,
                    "tenant_id": tenant,
                    "fleet_installation_id": fleet,
                    "direction": "CENTER_TO_EDGE",
                    "peer_installation_id": origin,
                    "peer_tenant_id": origin_tenant,
                    "peer_role": "EDGE",
                    "credential_id": uuid4(),
                    "state": "ACTIVE",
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
            ]
        ),
    )
    await fleet_svc.rotate_fleet_credential(session, tenant_id=tenant, actor_id=uuid4(), fleet_id=fleet)
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=str(origin))

    lock_mock.reset_mock()
    monkeypatch.setattr(fleet_svc, "fetch_one", AsyncMock(return_value={"rotation_state": "CONFIRMED"}))
    await fleet_svc.confirm_credential_rotation(
        session,
        peer={"tenant_id": tenant, "origin_installation_id": str(origin), "fleet_installation_id": fleet,
              "origin_tenant_id": origin_tenant, "peer_trust_id": trust_id, "key_version": 2, "credential_id": cred},
        body={"credential_id": str(cred)},
    )
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=str(origin))

    lock_mock.reset_mock()
    await fleet_svc.set_edge_paused_on_center(session, tenant_id=tenant, actor_id=uuid4(), fleet_id=fleet, paused=True)
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=str(origin))

    lock_for_fleet = AsyncMock()
    monkeypatch.setattr(fleet_svc, "lock_replica_peer_for_fleet", lock_for_fleet)
    await fleet_svc.handle_pair_complete(
        session,
        peer={"tenant_id": tenant, "origin_installation_id": origin, "fleet_installation_id": fleet},
        body={"request_id": str(uuid4())},
    )
    lock_for_fleet.assert_awaited_once_with(
        session,
        tenant_id=tenant,
        fleet_id=fleet,
        origin_installation_id=origin,
    )

    lock_mock.reset_mock()
    monkeypatch.setattr(
        fleet_svc,
        "get_profile",
        AsyncMock(return_value={"role": "CENTER", "installation_id": str(uuid4()), "display_name": "Center"}),
    )
    monkeypatch.setattr(fleet_svc, "_issue_center_trust_params", lambda **kw: ("raw", cred, {}))
    monkeypatch.setattr(fleet_svc, "validate_display_name", lambda value: value)
    monkeypatch.setattr(fleet_svc, "validate_peer_https_url", lambda value, **kw: value)
    monkeypatch.setattr(fleet_svc, "normalize_fingerprint", lambda value, **kw: "a" * 64)
    request_id = uuid4()
    monkeypatch.setattr(
        fleet_svc,
        "fetch_one",
        AsyncMock(
            side_effect=[
                {"tenant_id": tenant},
                {"tenant_id": tenant, "state": "OPEN", "expires_at": utcnow() + timedelta(minutes=5), "challenge_nonce": "nonce"},
                None,
            ]
        ),
    )
    await fleet_svc.handle_pair_register(
        session,
        body={
            "request_id": str(request_id),
            "challenge_nonce": "nonce",
            "origin_installation_id": str(origin),
            "origin_tenant_id": str(origin_tenant),
            "label": "Edge fixture",
            "edge_endpoint": "https://edge.invalid",
            "edge_tls_fingerprint": "a" * 64,
        },
    )
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=origin)

    lock_mock.reset_mock()
    center_tenant = uuid4()
    monkeypatch.setattr(fleet_svc, "_tenant_id_of_node", AsyncMock(return_value=center_tenant))
    monkeypatch.setattr(fleet_svc, "tokens_equal", lambda a, b: True)
    monkeypatch.setattr(
        fleet_svc,
        "fetch_one",
        AsyncMock(
            side_effect=[
                {
                    "request_id": uuid4(),
                    "expires_at": utcnow() + timedelta(minutes=5),
                    "failed_attempts": 0,
                    "max_attempts": 5,
                    "code_hash": "hash",
                },
                None,
            ]
        ),
    )
    await fleet_svc.handle_outbound_register(
        session,
        body={
            "pairing_code": "code",
            "origin_installation_id": str(origin),
            "origin_tenant_id": str(origin_tenant),
            "label": "Edge fixture",
            "edge_endpoint": "https://edge.invalid",
            "edge_tls_fingerprint": "a" * 64,
        },
    )
    lock_mock.assert_awaited_once_with(session, tenant_id=center_tenant, origin_installation_id=origin)


@pytest.mark.asyncio
async def test_epoch_transition_takes_peer_lock_before_global_lock_and_writes(monkeypatch):
    tenant, origin, origin_tenant = uuid4(), uuid4(), uuid4()
    order = []
    session = _FakePgSession()
    lock_mock = AsyncMock(side_effect=lambda *a, **k: order.append("peer_lock"))
    sync_mock = AsyncMock(side_effect=lambda *a, **k: order.append("sync_tx"))
    execute_mock = AsyncMock(side_effect=lambda *a, **k: order.append("execute"))
    monkeypatch.setattr(delivery, "lock_replica_peer", lock_mock)
    monkeypatch.setattr(delivery, "_sync_tx", sync_mock)
    monkeypatch.setattr(delivery, "execute", execute_mock)

    async def insert_epoch(_session, sql, params):
        assert "INSERT INTO replica_origin_epochs" in sql and "RETURNING current_epoch" in sql
        order.append("advance")
        return {"current_epoch": params["ep"]}

    monkeypatch.setattr(delivery, "fetch_one", insert_epoch)
    result = await delivery.handle_epoch_transition(
        session,
        peer={"tenant_id": tenant, "origin_installation_id": origin, "origin_tenant_id": origin_tenant},
        body={"new_epoch": 2, "reason": "RESET_FIXTURE"},
    )

    assert result["status"] == "FENCED"
    lock_mock.assert_awaited_once_with(session, tenant_id=tenant, origin_installation_id=origin)
    sync_mock.assert_awaited_once_with(session, lock_key=74200404)
    assert order == ["peer_lock", "sync_tx", "advance", "execute"]
