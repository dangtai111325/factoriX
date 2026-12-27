"""Phase 2 Gate G2 tests: SSRF/TLS policy, machine auth, and durable Edge-Center pairing lifecycle."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from factorix.transport.http.guards import require_machine_peer
from factorix.application.fleet import (
    create_pairing_code,
    get_machine_identity,
    handle_pair_complete,
    handle_pair_register,
    handle_pair_request,
    parse_host_port,
    probe_edge,
    resolve_and_check_target,
    revoke_fleet_edge,
    set_test_requester,
    start_lan_pair,
    validate_peer_https_url,
)
from factorix.application.fleet import service as fleet_svc
from factorix.application.fleet.endpoint_policy import fetch_peer_json
from factorix.platform.errors import AppError
from factorix.platform.security import new_fernet


def test_host_port_and_url_ssrf_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parse_host_port("192.168.10.25", 8443) == ("192.168.10.25", "https://192.168.10.25:8443")
    assert parse_host_port("[::1]", 8443) == ("::1", "https://[::1]:8443")

    for bad in ("https://192.168.1.5", "192.168.1.5/api", "user@192.168.1.5", "192.168.1.5:8080", "192.168.1.5?x=1"):
        with pytest.raises(AppError) as exc:
            parse_host_port(bad, 8443)
        assert exc.value.status == 422 and exc.value.code == "INVALID_HOST"

    assert validate_peer_https_url("https://center.local:8443/") == "https://center.local:8443"
    for bad_url in ("http://center.local:8443", "https://u:p@center.local:8443", "https://center.local:8443?a=1"):
        with pytest.raises(AppError) as exc:
            validate_peer_https_url(bad_url)
        assert exc.value.status == 422

    monkeypatch.delenv("FACTORIX_ALLOW_LOOPBACK_PEERS", raising=False)
    monkeypatch.delenv("FACTORIX_MANAGEMENT_NETWORKS", raising=False)
    for forbidden in ("https://169.254.169.254:443", "https://127.0.0.1:8443", "https://0.0.0.0:8443", "https://224.0.0.1:8443"):
        with pytest.raises(AppError) as exc:
            resolve_and_check_target(forbidden)
        assert exc.value.status == 422 and exc.value.code == "ENDPOINT_FORBIDDEN"

    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    target = resolve_and_check_target("https://127.0.0.1:8443")
    assert target.pinned_ip == "127.0.0.1" and target.port == 8443

    monkeypatch.setenv("FACTORIX_MANAGEMENT_NETWORKS", "10.20.0.0/16")
    with pytest.raises(AppError) as exc2:
        resolve_and_check_target("https://192.168.50.1:8443")
    assert exc2.value.status == 422 and exc2.value.code == "ENDPOINT_NOT_ALLOWED"


async def test_tls_fingerprint_mismatch_aborts_before_sending_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    seen_calls: list[str] = []

    async def fake_requester(base: str, path: str, **_kw: Any) -> tuple[int, dict[str, Any], str]:
        seen_calls.append(f"{base}{path}")
        return 200, {"ok": True}, "b" * 64

    set_test_requester(fake_requester)
    try:
        with pytest.raises(AppError) as exc:
            await fetch_peer_json(
                "https://127.0.0.1:8443",
                "/api/v1/replication/pair/request",
                method="POST",
                json_body={"pairing_code": "secret"},
                expected_fingerprint="a" * 64,
            )
        assert exc.value.status == 502 and exc.value.code == "TLS_FINGERPRINT_MISMATCH"
        assert len(seen_calls) == 1
    finally:
        set_test_requester(None)


async def test_machine_auth_rejects_cookies_cleartext_and_revoked(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = require_machine_peer(required_scope="replication", required_local_role="CENTER")
    dep_fn = guard

    async def _req(scheme: str, auth: str | None) -> Any:
        headers = {"authorization": auth} if auth else {}
        return SimpleNamespace(url=SimpleNamespace(scheme=scheme, path="/api/v1/replication/heartbeat"), headers=headers)

    monkeypatch.delenv("FACTORIX_ALLOW_INSECURE_LOCAL_TEST", raising=False)
    with pytest.raises(AppError) as exc_http:
        await dep_fn(await _req("http", "Bearer tok"), SimpleNamespace())  # type: ignore[arg-type]
    assert exc_http.value.status == 403 and exc_http.value.code == "HTTPS_REQUIRED"

    with pytest.raises(AppError) as exc_no_auth:
        await dep_fn(await _req("https", None), SimpleNamespace())  # type: ignore[arg-type]
    assert exc_no_auth.value.status == 401 and exc_no_auth.value.code == "MACHINE_UNAUTHORIZED"

    from factorix.application.fleet import machine_auth as ma

    monkeypatch.setattr(ma, "get_profile", lambda _s: _async_val({"role": "CENTER", "installation_id": uuid4()}))
    monkeypatch.setattr(
        ma,
        "fetch_one",
        lambda _s, _sql, _p: _async_val({"state": "REVOKED", "revoked_at": datetime.now(timezone.utc)}),
    )
    with pytest.raises(AppError) as exc_rev:
        await dep_fn(await _req("https", "Bearer secret-tok"), SimpleNamespace())  # type: ignore[arg-type]
    assert exc_rev.value.status == 401 and exc_rev.value.code == "CREDENTIAL_REVOKED"


async def test_live_peer_requires_direct_tls_even_with_http_test_setting(monkeypatch):
    from factorix.application.fleet.machine_auth import authenticate_live_peer

    monkeypatch.setenv("FACTORIX_ALLOW_INSECURE_LOCAL_TEST", "1")
    for scheme, port in (("ws", 8443), ("wss", 8080), ("wss", None)):
        with pytest.raises(AppError) as exc:
            await authenticate_live_peer(SimpleNamespace(), "Bearer fixture", scheme=scheme, listener_port=port)
        assert exc.value.code == "WSS_REQUIRED"


@pytest.mark.parametrize("changes, expected", [
    ({}, None),
    ({"state": "REVOKED"}, "CREDENTIAL_REVOKED"),
    ({"scopes_json": []}, "MACHINE_SCOPE_DENIED"),
    ({"direction": "EDGE_TO_CENTER"}, "LIVE_PEER_NOT_ENROLLED"),
    ({"peer_role": "CENTER"}, "LIVE_PEER_NOT_ENROLLED"),
    ({"enrollment_state": "REGISTERED"}, "LIVE_PEER_NOT_ENROLLED"),
    ({"fleet_origin_tenant_id": None}, "LIVE_PEER_NOT_ENROLLED"),
    ({"fleet_tenant_id": None}, "LIVE_PEER_NOT_ENROLLED"),
    ({"fleet_paused": True}, "LIVE_PEER_PAUSED"),
    ({"security_suspended": True}, "LIVE_PEER_PAUSED"),
])
async def test_live_peer_requires_confirmed_edge_and_matching_fleet(monkeypatch, changes, expected):
    from factorix.application.fleet import machine_auth as app

    tenant, origin, origin_tenant, peer_id = (uuid4() for _ in range(4))
    row = dict(id=peer_id, tenant_id=tenant, fleet_tenant_id=tenant, fleet_installation_id=uuid4(),
               peer_installation_id=origin, fleet_origin_id=origin, peer_tenant_id=origin_tenant,
               fleet_origin_tenant_id=origin_tenant, peer_role="EDGE", direction="CENTER_TO_EDGE",
               enrollment_state="CONFIRMED", scopes_json=["replication"], state="ACTIVE",
               peer_endpoint="https://edge.test:8443", peer_tls_fingerprint="a" * 64,
               credential_id=uuid4(), key_version=1)
    row.update(changes)
    monkeypatch.setattr(app, "get_profile", lambda _: _async_val({"role": "CENTER"}))
    monkeypatch.setattr(app, "fetch_one", lambda *_: _async_val(row))
    kwargs = dict(scheme="wss", listener_port=8443)
    if expected:
        with pytest.raises(AppError) as exc:
            await app.authenticate_live_peer(SimpleNamespace(), "Bearer fixture", **kwargs)
        assert exc.value.code == expected
    else:
        peer = await app.authenticate_live_peer(SimpleNamespace(), "Bearer fixture", **kwargs)
        assert peer["peer_trust_id"] == peer_id and peer["origin_tenant_id"] == origin_tenant


async def _async_val(val: Any) -> Any:
    return val


async def test_full_two_node_lan_pairing_wrong_code_lockout_and_revoke(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    data_key = new_fernet.__globals__["Fernet"].generate_key().decode("ascii")
    settings_obj = SimpleNamespace(data_key=data_key, data_dir="/tmp")
    monkeypatch.setattr(fleet_svc, "get_settings", lambda: settings_obj)

    class NodeStore:
        def __init__(self, role: str, ep: str, fp: str) -> None:
            self.role = role
            self.inst_id = uuid4()
            self.tenant_id = uuid4()
            self.actor_id = uuid4()
            self.ep = ep
            self.fp = fp
            self.profile = {
                "installation_id": self.inst_id,
                "role": role,
                "display_name": f"{role} Node",
                "advertised_endpoint": ep,
                "tls_fingerprint": fp,
            }
            self.pairing: dict[str, dict[str, Any]] = {}
            self.fleet: dict[str, dict[str, Any]] = {}
            self.trust: list[dict[str, Any]] = []
            self.mounts: dict[str, dict[str, Any]] = {}

    edge = NodeStore("EDGE", "https://127.0.0.1:8444", "e" * 64)
    center = NodeStore("CENTER", "https://127.0.0.1:8443", "c" * 64)

    class FakeSession:
        def __init__(self, node: NodeStore) -> None:
            self.node = node

        async def commit(self) -> None:
            return None

    async def routed_fetch_one(s: FakeSession, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        n = s.node
        if "FROM tenants" in sql:
            return {"id": n.tenant_id}
        if "FROM peer_trust WHERE direction = 'EDGE_TO_CENTER'" in sql:
            for t in n.trust:
                if t["direction"] == "EDGE_TO_CENTER" and t["state"] in {"ACTIVE", "ROTATING"}:
                    return t
            return None
        if "FROM pairing_sessions" in sql and "ORDER BY created_at DESC" in sql:
            opens = [p for p in n.pairing.values() if p["state"] == "OPEN"]
            return sorted(opens, key=lambda x: x["created_at"], reverse=True)[0] if opens else None
        if "FROM pairing_sessions WHERE request_id" in sql:
            return n.pairing.get(str(params["id"]))
        if "FROM pairing_sessions ps" in sql:
            ps = n.pairing.get(str(params["id"]))
            if ps is None:
                return None
            fi = next((f for f in n.fleet.values() if str(f["origin_installation_id"]) == str(ps.get("peer_installation_id"))), None)
            return {**ps, "fleet_installation_id": fi["id"] if fi else None, "enrollment_state": fi["enrollment_state"] if fi else None, "link_status": fi["link_status"] if fi else None}
        if "FROM fleet_installations WHERE tenant_id" in sql:
            oid = str(params["oid"])
            return next((f for f in n.fleet.values() if str(f["origin_installation_id"]) == oid), None)
        if "FROM fleet_installations fi" in sql:
            fi = n.fleet.get(str(params["fid"]))
            return {**fi, "mount_status": "UNBOUND", "catalog_revision": 0} if fi else None
        return None

    async def routed_fetch_all(s: FakeSession, sql: str, _p: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM peer_trust" in sql:
            return s.node.trust
        if "UPDATE pairing_sessions" in sql:
            return []
        return []

    async def routed_execute(s: FakeSession, sql: str, params: dict[str, Any]) -> None:
        n = s.node
        now = datetime.now(timezone.utc)
        if "INSERT INTO pairing_sessions" in sql:
            n.pairing[str(params["request_id"])] = {
                "request_id": params["request_id"],
                "tenant_id": params["tenant_id"],
                "direction": params.get("direction") or "CENTER_PAIR_REQUEST",
                "code_hash": params["code_hash"],
                "challenge_nonce": params["nonce"],
                "peer_endpoint": params.get("edge_base"),
                "peer_tls_fingerprint": params.get("exp_fp"),
                "intended_label": params.get("label"),
                "content_hash": params.get("content_hash"),
                "state": "OPEN",
                "failed_attempts": 0,
                "max_attempts": 5,
                "expires_at": params["expires_at"],
                "created_at": now,
                "export_scope_json": {"mode": "ALL"},
            }
        elif "UPDATE pairing_sessions" in sql:
            if "id" not in params and "REVOKED" in sql:
                for p in n.pairing.values():
                    if p.get("direction") == params.get("direction") and p.get("state") == "OPEN":
                        p["state"] = "REVOKED"
                return
            ps = n.pairing.get(str(params.get("id")))
            if ps:
                if "failed_attempts" in sql:
                    ps["failed_attempts"] = params["a"]
                    ps["state"] = params["st"]
                elif "RESERVED" in sql:
                    ps["state"] = "RESERVED"
                    ps["peer_installation_id"] = params.get("cid")
                elif "REGISTERED" in sql:
                    ps["state"] = "REGISTERED"
                    ps["peer_installation_id"] = params.get("oid")
                elif "CONFIRMED" in sql:
                    ps["state"] = "CONFIRMED"
                    ps["completed_at"] = now
                elif "FAILED" in sql:
                    ps["state"] = "FAILED"
                    ps["error_code"] = params.get("code")
                elif "OPEN" in sql:
                    ps["state"] = "OPEN"
        elif "INSERT INTO fleet_installations" in sql:
            n.fleet[str(params["fleet_id"])] = {
                "id": params["fleet_id"],
                "tenant_id": params["tenant_id"],
                "origin_installation_id": params["origin_inst_id"],
                "origin_tenant_id": params["origin_tenant_id"],
                "label": params["label"],
                "peer_endpoint": params["edge_endpoint"],
                "tls_fingerprint": params["edge_fp"],
                "software_version": params["sw"],
                "protocol_min": 1,
                "protocol_max": 1,
                "enrollment_state": "REGISTERED",
                "link_status": "PAIRING",
                "runtime_health": "UNKNOWN",
                "sync_state": "INITIAL_SYNC",
                "desired_paused": False,
                "desired_policy_revision": 1,
                "applied_policy_revision": 0,
                "version": 1,
                "created_at": now,
                "updated_at": now,
            }
        elif "UPDATE fleet_installations" in sql:
            fi = n.fleet.get(str(params["fid"]))
            if fi:
                if "CONFIRMED" in sql:
                    fi["enrollment_state"] = "CONFIRMED"
                    fi["link_status"] = "ONLINE"
                    fi["last_seen_at"] = now
                elif "REVOKED" in sql:
                    fi["enrollment_state"] = "REVOKED"
                    fi["link_status"] = "REVOKED"
                    fi["revoked_at"] = now
        elif "INSERT INTO peer_trust" in sql:
            n.trust.append(
                {
                    "id": params["id"],
                    "tenant_id": params["tid"] if "tid" in params else params["tenant_id"],
                    "fleet_installation_id": params.get("fleet_id"),
                    "direction": "CENTER_TO_EDGE" if "CENTER_TO_EDGE" in sql else "EDGE_TO_CENTER",
                    "peer_installation_id": params.get("origin_inst_id") or params.get("peer_id"),
                    "peer_tenant_id": params.get("origin_tenant_id") or params.get("peer_tid"),
                    "token_hash": params.get("token_hash"),
                    "state": "ACTIVE",
                }
            )
        elif "UPDATE peer_trust" in sql:
            fid = str(params.get("fid") or params.get("fleet_id") or "")
            for t in n.trust:
                if str(t.get("fleet_installation_id") or "") == fid:
                    t["state"] = "REVOKED"

    monkeypatch.setattr(fleet_svc, "get_profile", lambda s: _async_val(s.node.profile))
    monkeypatch.setattr(fleet_svc, "fetch_one", routed_fetch_one)
    monkeypatch.setattr(fleet_svc, "fetch_all", routed_fetch_all)
    monkeypatch.setattr(fleet_svc, "execute", routed_execute)
    monkeypatch.setattr(fleet_svc, "audit", lambda *_a, **_kw: _async_val(None))

    edge_s = FakeSession(edge)
    center_s = FakeSession(center)

    async def in_proc_peer(base: str, path: str, *, method: str = "GET", json_body: Any = None, headers: Any = None, **_kw: Any) -> tuple[int, dict[str, Any], str]:
        target_node = edge if ":8444" in base else center
        target_s = edge_s if target_node is edge else center_s
        try:
            if path == "/api/v1/replication/identity":
                return 200, await get_machine_identity(target_s), target_node.fp  # type: ignore[arg-type]
            if path == "/api/v1/replication/pair/request":
                return 200, await handle_pair_request(target_s, json_body), target_node.fp  # type: ignore[arg-type]
            if path == "/api/v1/replication/pair/register":
                return 200, await handle_pair_register(target_s, json_body), target_node.fp  # type: ignore[arg-type]
            if path == "/api/v1/replication/pair/complete":
                tok = (headers or {}).get("Authorization", "").replace("Bearer ", "")
                from factorix.platform.security import hash_token

                th = hash_token(tok)
                tr = next((t for t in center.trust if t.get("token_hash") == th and t["state"] == "ACTIVE"), None)
                if tr is None:
                    return 401, {"error": {"code": "MACHINE_UNAUTHORIZED", "message": "Revoked"}}, target_node.fp
                peer_obj = {
                    "fleet_installation_id": tr["fleet_installation_id"],
                    "tenant_id": tr["tenant_id"],
                    "origin_installation_id": tr["peer_installation_id"],
                }
                return 200, await handle_pair_complete(target_s, peer_obj, json_body), target_node.fp  # type: ignore[arg-type]
        except AppError as exc:
            return exc.status, {"error": {"code": exc.code, "message": exc.message}}, target_node.fp
        return 404, {}, target_node.fp

    set_test_requester(in_proc_peer)
    try:
        # 1. Probe Edge from Center (no DB writes)
        probed = await probe_edge(center_s, host="127.0.0.1", port=8444)  # type: ignore[arg-type]
        assert probed["tls_fingerprint"] == edge.fp
        assert probed["peer"]["pairing_available"] is True  # unpaired Edge is ready for pairing
        assert center.fleet == {}

        # 2. Generate invite on Edge
        invite = await create_pairing_code(edge_s, tenant_id=edge.tenant_id, actor_id=edge.actor_id)  # type: ignore[arg-type]
        assert len(invite["pairing_code"]) >= 24

        # 3. Wrong code 5 times -> locks out on 5th attempt
        for i in range(4):
            with pytest.raises(AppError) as bad:
                await start_lan_pair(
                    center_s,  # type: ignore[arg-type]
                    tenant_id=center.tenant_id,
                    actor_id=center.actor_id,
                    label="Edge Line 1",
                    host="127.0.0.1",
                    port=8444,
                    expected_fingerprint=edge.fp,
                    pairing_code=f"wrong-code-{i}",
                    center_url=center.ep,
                )
            assert bad.value.code == "INVALID_PAIRING_CODE"

        with pytest.raises(AppError) as locked:
            await start_lan_pair(
                center_s,  # type: ignore[arg-type]
                tenant_id=center.tenant_id,
                actor_id=center.actor_id,
                label="Edge Line 1",
                host="127.0.0.1",
                port=8444,
                expected_fingerprint=edge.fp,
                pairing_code="wrong-5",
                center_url=center.ep,
            )
        assert locked.value.code == "PAIRING_LOCKED"

        # 4. Generate fresh invite & pair cleanly
        invite2 = await create_pairing_code(edge_s, tenant_id=edge.tenant_id, actor_id=edge.actor_id)  # type: ignore[arg-type]
        paired = await start_lan_pair(
            center_s,  # type: ignore[arg-type]
            tenant_id=center.tenant_id,
            actor_id=center.actor_id,
            label="Edge Line 1",
            host="127.0.0.1",
            port=8444,
            expected_fingerprint=edge.fp,
            pairing_code=invite2["pairing_code"],
            center_url=center.ep,
        )
        assert paired["state"] == "CONFIRMED"
        assert paired["enrollment_state"] == "CONFIRMED"
        assert paired["link_status"] == "ONLINE"
        assert len(center.fleet) == 1
        assert len(edge.trust) == 1 and edge.trust[0]["direction"] == "EDGE_TO_CENTER"

        # 5. Revoke on Center -> invalidates trust without removing Edge local state
        fid = next(iter(center.fleet.values()))["id"]
        revoked = await revoke_fleet_edge(center_s, tenant_id=center.tenant_id, actor_id=center.actor_id, fleet_id=fid)  # type: ignore[arg-type]
        assert revoked["enrollment_state"] == "REVOKED" and revoked["link_status"] == "REVOKED"
        assert all(t["state"] == "REVOKED" for t in center.trust)
    finally:
        set_test_requester(None)


async def test_peer_clock_stamp_runs_on_dispatch_after_target_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")
    body = {}
    observed = []

    def stamp():
        observed.append("stamp")
        body["clock"] = "sent"

    async def requester(base, path, **kwargs):
        observed.append(kwargs["json_body"]["clock"])
        return 200, {}, "a" * 64

    set_test_requester(requester)
    try:
        with pytest.raises(AppError):
            await fetch_peer_json("http://127.0.0.1", "/clock", json_body=body, before_send=stamp)
        assert not observed
        await fetch_peer_json("https://127.0.0.1:8443", "/clock", method="POST", json_body=body, before_send=stamp)
        assert observed == ["stamp", "sent"]
    finally:
        set_test_requester(None)
