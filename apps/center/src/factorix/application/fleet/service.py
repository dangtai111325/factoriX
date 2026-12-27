"""Fleet registry, durable LAN/outbound pairing, credential rotation, and heartbeat."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet.clock import HeartbeatClock, error_bound
from factorix.application.fleet.endpoint_policy import (
    fetch_peer_json,
    normalize_fingerprint,
    parse_host_port,
    resolve_and_check_target,
    validate_peer_https_url,
)
from factorix.application.fleet.history import attach_history, public_summary
from factorix.application.fleet.progress import (
    FLEET_HAS_PENDING_SQL,
    fleet_sync_progress as _fleet_sync_progress,
    fleet_sync_state as _fleet_sync_state,
    optional_nonneg_int as _optional_nonneg_int,
)
from factorix.application.installation import get_profile
from factorix.application.installation.service import validate_display_name
from factorix.application.installation.tls_identity import ensure_tls_identity, read_tls_fingerprint
from factorix.application.replication.peer_lock import lock_replica_peer, lock_replica_peer_for_fleet
from factorix.domain.health import heartbeat_fresh
from factorix.modules.common import as_uuid, audit, execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret, encrypt_secret, hash_token, new_token, tokens_equal
from factorix.platform.settings import get_settings

PROTOCOL_MIN = 1
PROTOCOL_MAX = 1
SOFTWARE_VERSION = os.getenv("FACTORIX_RELEASE_VERSION", "").strip() or "dev"
PAIRING_CODE_TTL_MINUTES = 10
CREDENTIAL_OVERLAP_MINUTES = 15
HEARTBEAT_OFFLINE_AFTER_S = 20


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def _sync_tx(session: AsyncSession, lock_key: int | None = None) -> None:
    if not _is_postgres(session):
        return
    await session.execute(text("SET LOCAL synchronous_commit = on"))
    if lock_key is not None:
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key})


def _fingerprint_for_node(profile: dict[str, Any]) -> str:
    fp = profile.get("tls_fingerprint")
    if fp:
        return str(fp)
    cfg = get_settings()
    existing = read_tls_fingerprint(cfg.data_dir)
    if existing:
        return existing
    _, _, generated = ensure_tls_identity(cfg.data_dir, str(profile["installation_id"]))
    return generated


def _validate_export_scope(scope: dict[str, Any] | None) -> dict[str, Any]:
    if not scope:
        return {"mode": "ALL", "resource_ids": [], "denied_resource_ids": [], "denied_signal_ids": [], "denied_field_paths": []}
    mode = str(scope.get("mode") or "ALL").upper()
    if mode not in {"ALL", "SELECTED"}:
        raise AppError(422, "INVALID_SCOPE", "Export scope mode must be ALL or SELECTED.")
    return {
        "mode": mode,
        "resource_ids": [str(x) for x in (scope.get("resource_ids") or [])],
        "denied_resource_ids": [str(x) for x in (scope.get("denied_resource_ids") or [])],
        "denied_signal_ids": [str(x) for x in (scope.get("denied_signal_ids") or [])],
        "denied_field_paths": [str(x) for x in (scope.get("denied_field_paths") or [])],
    }


def _scope_summary(export_scope: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": export_scope.get("mode", "ALL"),
        "included_resources": len(export_scope.get("resource_ids") or []),
        "denied_resources": len(export_scope.get("denied_resource_ids") or []),
        "denied_signals": len(export_scope.get("denied_signal_ids") or []),
        "denied_fields": len(export_scope.get("denied_field_paths") or []),
    }


async def _tenant_id_of_node(session: AsyncSession) -> UUID:
    row = await fetch_one(session, "SELECT id FROM tenants ORDER BY created_at ASC NULLS LAST LIMIT 1", {})
    if row is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "No local tenant initialized.")
    return as_uuid(row["id"])


async def get_machine_identity(session: AsyncSession) -> dict[str, Any]:
    """Minimal peer identity returned by `GET /api/v1/replication/identity` (no inventory or secrets)."""
    profile = await get_profile(session)
    if profile is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Installation setup has not completed.")
    role = str(profile["role"]).upper()
    fp = _fingerprint_for_node(profile)

    pairing_available = False
    if role == "EDGE":
        active_trust = await fetch_one(
            session,
            "SELECT id FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
            {},
        )
        pairing_available = active_trust is None
    else:
        open_invite = await fetch_one(
            session,
            "SELECT request_id FROM pairing_sessions WHERE direction = 'CENTER_INVITE' AND state = 'OPEN' AND expires_at > now() LIMIT 1",
            {},
        )
        pairing_available = open_invite is not None

    return {
        "installation_id": str(profile["installation_id"]),
        "role": role,
        "display_name": str(profile["display_name"]),
        "software_version": SOFTWARE_VERSION,
        "protocol_min": PROTOCOL_MIN,
        "protocol_max": PROTOCOL_MAX,
        "pairing_available": pairing_available,
        "tls_fingerprint": fp,
        "advertised_endpoint": profile.get("advertised_endpoint"),
    }


async def create_pairing_code(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    export_scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a >=192-bit one-time pairing code stored only as SHA-256 hash (10 min TTL)."""
    profile = await get_profile(session)
    if profile is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Installation setup is required.")
    role = str(profile["role"]).upper()
    direction = "EDGE_INVITE" if role == "EDGE" else "CENTER_INVITE"

    await _sync_tx(session, lock_key=74200201)
    if role == "EDGE":
        active = await fetch_one(
            session,
            "SELECT id FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
            {},
        )
        if active is not None:
            raise AppError(409, "ALREADY_PAIRED", "Disconnect or revoke the current Center before generating a pairing code.")

    scope = _validate_export_scope(export_scope) if role == "EDGE" else {}
    # Revoke prior unused invites of the same direction cleanly
    now = utcnow()
    await execute(
        session,
        """
        UPDATE pairing_sessions
        SET state = 'REVOKED', updated_at = :now
        WHERE tenant_id = :tenant_id AND direction = :direction AND state = 'OPEN'
        """,
        {"tenant_id": tenant_id, "direction": direction, "now": now},
    )

    raw_code = secrets.token_urlsafe(24)
    request_id = uuid4()
    expires_at = now + timedelta(minutes=PAIRING_CODE_TTL_MINUTES)
    await execute(
        session,
        """
        INSERT INTO pairing_sessions (
            request_id, tenant_id, direction, code_hash, challenge_nonce,
            export_scope_json, state, failed_attempts, max_attempts, expires_at, created_at, updated_at
        )
        VALUES (
            :request_id, :tenant_id, :direction, :code_hash, :nonce,
            CAST(:scope AS jsonb), 'OPEN', 0, 5, :expires_at, :now, :now
        )
        """,
        {
            "request_id": request_id,
            "tenant_id": tenant_id,
            "direction": direction,
            "code_hash": hash_token(raw_code),
            "nonce": secrets.token_urlsafe(16),
            "scope": json.dumps(scope),
            "expires_at": expires_at,
            "now": now,
        },
    )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="PAIRING_CODE_CREATED",
        actor_id=actor_id,
        entity_type="pairing_session",
        entity_id=request_id,
        before=None,
        after={"direction": direction, "expires_at": expires_at.isoformat()},
        correlation_id=uuid4().hex,
    )
    return {
        "request_id": str(request_id),
        "role": role,
        "direction": direction,
        "pairing_code": raw_code,
        "expires_at": expires_at,
        "tls_fingerprint": _fingerprint_for_node(profile),
        "advertised_endpoint": profile.get("advertised_endpoint"),
        "export_scope": scope,
    }


async def revoke_pairing_code(session: AsyncSession, *, tenant_id: UUID, actor_id: UUID) -> dict[str, Any]:
    now = utcnow()
    res = await fetch_all(
        session,
        """
        UPDATE pairing_sessions
        SET state = 'REVOKED', updated_at = :now
        WHERE tenant_id = :tenant_id AND direction IN ('EDGE_INVITE', 'CENTER_INVITE') AND state = 'OPEN'
        RETURNING request_id
        """,
        {"tenant_id": tenant_id, "now": now},
    )
    if res:
        await audit(
            session,
            tenant_id=tenant_id,
            event_type="PAIRING_CODE_REVOKED",
            actor_id=actor_id,
            entity_type="pairing_session",
            entity_id=as_uuid(res[0]["request_id"]),
            before=None,
            after={"revoked_count": len(res)},
            correlation_id=uuid4().hex,
        )
    return {"revoked": len(res)}


async def probe_edge(session: AsyncSession, *, host: str, port: int = 8443) -> dict[str, Any]:
    """Probe an Edge host:port (supporting HTTP:8080 discovery -> mandatory TLS:8443 identity + SHA-256 fingerprint) (6.2)."""
    profile = await get_profile(session)
    if profile is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Setup required.")
    clean_host, base_url = parse_host_port(host, port)
    stages: list[dict[str, Any]] = []
    target = resolve_and_check_target(base_url, field_name="host")
    stages.append({"stage": "dns", "ok": True, "detail": f"Resolved to {target.pinned_ip}"})

    # If user entered standard HTTP app port (e.g. 8080), discover the Edge's TLS endpoint first,
    # then always perform the verified HTTPS TLS probe to obtain the real SHA-256 fingerprint.
    if int(port) == 8080:
        disc_url = f"http://{clean_host}:8080"
        try:
            d_code, d_payload, _ = await fetch_peer_json(disc_url, "/api/v1/replication/identity", max_bytes=65536, timeout_s=4.0)
            if d_code == 200 and isinstance(d_payload, dict):
                adv = str(d_payload.get("advertised_endpoint") or "").strip()
                if adv.startswith("https://"):
                    base_url = adv.rstrip("/")
                else:
                    base_url = f"https://{clean_host}:8443"
            else:
                base_url = f"https://{clean_host}:8443"
        except Exception:
            base_url = f"https://{clean_host}:8443"
        resolve_and_check_target(base_url, field_name="host")

    status_code, payload, fp = await fetch_peer_json(base_url, "/api/v1/replication/identity", max_bytes=65536)
    if status_code >= 400:
        err = (payload.get("error") or {}) if isinstance(payload, dict) else {}
        raise AppError(502, str(err.get("code") or "PEER_PROBE_FAILED"), str(err.get("message") or f"Peer returned HTTP {status_code}"))
    stages.append({"stage": "tls", "ok": True, "detail": f"TLS verified (SHA-256 {fp[:12]}…)"})

    peer_id = str(payload.get("installation_id") or "")
    peer_role = str(payload.get("role") or "").upper()
    if peer_id == str(profile["installation_id"]):
        raise AppError(422, "SELF_PAIRING_NOT_ALLOWED", "Cannot pair this installation with itself.")
    if peer_role != "EDGE":
        raise AppError(422, "WRONG_PEER_ROLE", "This installation is configured as Center; select an Edge installation.")
    stages.append({"stage": "identity", "ok": True, "detail": f"Edge '{payload.get('display_name')}'"})

    pmin = int(payload.get("protocol_min") or 0)
    pmax = int(payload.get("protocol_max") or 0)
    if pmax < PROTOCOL_MIN or pmin > PROTOCOL_MAX:
        raise AppError(
            422,
            "INCOMPATIBLE_VERSION",
            f"Peer protocol range {pmin}..{pmax} is incompatible with Center protocol {PROTOCOL_MIN}..{PROTOCOL_MAX}.",
        )
    stages.append({"stage": "compatibility", "ok": True, "detail": f"Protocol v{PROTOCOL_MIN} compatible"})
    stages.append(
        {
            "stage": "pairing",
            "ok": bool(payload.get("pairing_available")),
            "detail": "Ready for pairing" if payload.get("pairing_available") else "Already paired with a Center",
        }
    )

    return {
        "reachable": True,
        "endpoint": base_url,
        "tls_fingerprint": fp,
        "peer": payload,
        "stages": stages,
    }


def _resolve_center_url(profile: dict[str, Any], provided_url: str | None) -> str:
    raw = (provided_url or "").strip() or str(profile.get("advertised_endpoint") or "").strip()
    if not raw:
        raise AppError(
            422,
            "CENTER_ENDPOINT_REQUIRED",
            "Center reachable HTTPS URL is required so the Edge node can open outbound sync.",
            field_errors={"center_url": "Enter this Center node's reachable https://host:8443 address."},
        )
    return validate_peer_https_url(raw, field_name="center_url")


async def start_lan_pair(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    label: str,
    host: str,
    port: int,
    expected_fingerprint: str,
    pairing_code: str,
    center_url: str | None = None,
    request_id: UUID | None = None,
) -> dict[str, Any]:
    """Primary Center->Edge LAN pairing initiator (`POST /api/v1/fleet/edges/pair`)."""
    profile = await get_profile(session)
    if profile is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Setup required.")

    clean_label = validate_display_name(label)
    _clean_host, edge_base = parse_host_port(host, port)
    exp_fp = normalize_fingerprint(expected_fingerprint)
    assert exp_fp is not None
    clean_code = (pairing_code or "").strip()
    if not clean_code:
        raise AppError(422, "PAIRING_CODE_REQUIRED", "Pairing code is required.", field_errors={"pairing_code": "Enter pairing code."})
    center_https = _resolve_center_url(profile, center_url)
    resolve_and_check_target(edge_base, field_name="host")
    resolve_and_check_target(center_https, field_name="center_url")

    req_id = request_id or uuid4()
    nonce = secrets.token_urlsafe(24)
    content_hash = hashlib.sha256(f"{edge_base}|{exp_fp}|{clean_label}|{center_https}".encode("utf-8")).hexdigest()
    now = utcnow()
    expires_at = now + timedelta(minutes=PAIRING_CODE_TTL_MINUTES)

    await _sync_tx(session, lock_key=74200202)
    existing = await fetch_one(session, "SELECT * FROM pairing_sessions WHERE request_id = :id", {"id": req_id})
    if existing is not None:
        if existing.get("content_hash") == content_hash and existing["state"] in {"RESERVED", "REGISTERED", "CONFIRMED"}:
            return await get_pairing_status(session, tenant_id=tenant_id, request_id=req_id)
        raise AppError(409, "PAIRING_REQUEST_CONFLICT", "Pairing request ID already exists with different parameters.")

    await execute(
        session,
        """
        INSERT INTO pairing_sessions (
            request_id, tenant_id, direction, code_hash, challenge_nonce,
            peer_endpoint, peer_tls_fingerprint, intended_label, content_hash,
            state, expires_at, created_at, updated_at
        )
        VALUES (
            :request_id, :tenant_id, 'CENTER_PAIR_REQUEST', :code_hash, :nonce,
            :edge_base, :exp_fp, :label, :content_hash,
            'OPEN', :expires_at, :now, :now
        )
        """,
        {
            "request_id": req_id,
            "tenant_id": tenant_id,
            "code_hash": hash_token(clean_code),
            "nonce": nonce,
            "edge_base": edge_base,
            "exp_fp": exp_fp,
            "label": clean_label,
            "content_hash": content_hash,
            "expires_at": expires_at,
            "now": now,
        },
    )
    # Commit durable OPEN pairing session BEFORE calling Edge so outbound /pair/register sees it immediately.
    await session.commit()

    pair_payload = {
        "request_id": str(req_id),
        "center_installation_id": str(profile["installation_id"]),
        "center_tenant_id": str(tenant_id),
        "center_label": str(profile["display_name"]),
        "center_endpoint": center_https,
        "center_tls_fingerprint": _fingerprint_for_node(profile),
        "intended_edge_label": clean_label,
        "edge_endpoint": edge_base,
        "pairing_code": clean_code,
        "challenge_nonce": nonce,
    }
    try:
        status_code, resp_body, _ = await fetch_peer_json(
            edge_base,
            "/api/v1/replication/pair/request",
            method="POST",
            json_body=pair_payload,
            expected_fingerprint=exp_fp,
            timeout_s=15.0,
        )
    except AppError as exc:
        await execute(
            session,
            "UPDATE pairing_sessions SET state = 'FAILED', error_code = :code, error_message = :msg, updated_at = :now WHERE request_id = :id AND state = 'OPEN'",
            {"id": req_id, "code": exc.code, "msg": exc.message, "now": utcnow()},
        )
        await session.commit()
        raise

    if status_code >= 400:
        err = (resp_body.get("error") or {}) if isinstance(resp_body, dict) else {}
        err_code = str(err.get("code") or "EDGE_PAIR_REJECTED")
        err_msg = str(err.get("message") or f"Edge rejected pairing with HTTP {status_code}.")
        await execute(
            session,
            "UPDATE pairing_sessions SET state = 'FAILED', error_code = :code, error_message = :msg, updated_at = :now WHERE request_id = :id AND state IN ('OPEN', 'RESERVED')",
            {"id": req_id, "code": err_code, "msg": err_msg, "now": utcnow()},
        )
        await session.commit()
        raise AppError(status_code if status_code in {401, 403, 409, 422, 429} else 502, err_code, err_msg)

    await audit(
        session,
        tenant_id=tenant_id,
        event_type="EDGE_PAIR_INITIATED",
        actor_id=actor_id,
        entity_type="pairing_session",
        entity_id=req_id,
        before=None,
        after={"edge_endpoint": edge_base, "label": clean_label},
        correlation_id=uuid4().hex,
    )
    return await get_pairing_status(session, tenant_id=tenant_id, request_id=req_id)


async def handle_pair_request(session: AsyncSession, body: dict[str, Any]) -> dict[str, Any]:
    """Edge machine handler for `POST /api/v1/replication/pair/request` during LAN pairing."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        raise AppError(403, "ROLE_NOT_SUPPORTED", "Only an EDGE installation accepts LAN pair requests.")

    local_tenant = await _tenant_id_of_node(session)
    req_id = UUID(str(body["request_id"]))
    center_inst_id = UUID(str(body["center_installation_id"]))
    center_tenant_id = UUID(str(body["center_tenant_id"]))
    center_label = validate_display_name(str(body.get("center_label") or "Center"))
    center_endpoint = validate_peer_https_url(str(body["center_endpoint"]), field_name="center_endpoint")
    center_fp = normalize_fingerprint(str(body["center_tls_fingerprint"]), field_name="center_tls_fingerprint")
    edge_endpoint = validate_peer_https_url(str(body.get("edge_endpoint") or center_endpoint), field_name="edge_endpoint")
    pairing_code = str(body.get("pairing_code") or "").strip()
    challenge_nonce = str(body.get("challenge_nonce") or "").strip()
    assert center_fp is not None
    if not pairing_code or not challenge_nonce:
        raise AppError(422, "INVALID_PAIR_REQUEST", "Pairing code and challenge nonce are required.")
    if str(center_inst_id) == str(profile["installation_id"]):
        raise AppError(422, "SELF_PAIRING_NOT_ALLOWED", "Self-pairing is forbidden.")

    resolve_and_check_target(center_endpoint, field_name="center_endpoint")

    await _sync_tx(session, lock_key=74200203)
    active = await fetch_one(
        session,
        "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {},
    )
    if active is not None:
        if str(active["peer_installation_id"]) == str(center_inst_id):
            return {"status": "CONFIRMED", "origin_installation_id": str(profile["installation_id"])}
        raise AppError(409, "ALREADY_PAIRED", "This Edge installation is already paired to another Center.")

    now = utcnow()
    invite = await fetch_one(
        session,
        """
        SELECT * FROM pairing_sessions
        WHERE tenant_id = :tid AND direction = 'EDGE_INVITE' AND state = 'OPEN'
        ORDER BY created_at DESC LIMIT 1
        """,
        {"tid": local_tenant},
    )
    if invite is None:
        raise AppError(409, "NO_ACTIVE_INVITE", "Generate a pairing code on this Edge before pairing.")
    if invite["expires_at"] <= now:
        await execute(session, "UPDATE pairing_sessions SET state = 'EXPIRED', updated_at = :now WHERE request_id = :id", {"id": invite["request_id"], "now": now})
        await session.commit()
        raise AppError(409, "PAIRING_CODE_EXPIRED", "Pairing code has expired; generate a new code.")
    if int(invite["failed_attempts"]) >= int(invite["max_attempts"]):
        raise AppError(429, "PAIRING_LOCKED", "Too many invalid pairing code attempts; generate a new code.")

    if not tokens_equal(str(invite["code_hash"]), pairing_code):
        attempts = int(invite["failed_attempts"]) + 1
        new_state = "FAILED" if attempts >= int(invite["max_attempts"]) else "OPEN"
        await execute(
            session,
            "UPDATE pairing_sessions SET failed_attempts = :a, state = :st, updated_at = :now WHERE request_id = :id",
            {"id": invite["request_id"], "a": attempts, "st": new_state, "now": now},
        )
        await session.commit()
        if new_state == "FAILED":
            raise AppError(429, "PAIRING_LOCKED", "Too many invalid pairing code attempts; invite locked.")
        raise AppError(401, "INVALID_PAIRING_CODE", "Pairing code is incorrect.")

    # Reserve invite atomically before outbound calls
    await execute(
        session,
        """
        UPDATE pairing_sessions
        SET state = 'RESERVED',
            peer_installation_id = :cid,
            peer_endpoint = :ep,
            peer_tls_fingerprint = :fp,
            reserved_at = :now,
            updated_at = :now
        WHERE request_id = :id
        """,
        {"id": invite["request_id"], "cid": center_inst_id, "ep": center_endpoint, "fp": center_fp, "now": now},
    )
    await session.commit()

    # Step A: verify Center identity & pinned certificate over HTTPS before exchanging trust credential
    try:
        id_status, id_payload, _ = await fetch_peer_json(
            center_endpoint,
            "/api/v1/replication/identity",
            expected_fingerprint=center_fp,
            max_bytes=65536,
        )
        if id_status >= 400 or str(id_payload.get("role") or "").upper() != "CENTER" or str(id_payload.get("installation_id")) != str(center_inst_id):
            raise AppError(422, "INVALID_CENTER_IDENTITY", "Center endpoint identity mismatch.")

        # Step B: register Edge outbound with Center & obtain scoped credential
        reg_payload = {
            "request_id": str(req_id),
            "origin_installation_id": str(profile["installation_id"]),
            "origin_tenant_id": str(local_tenant),
            "label": str(body.get("intended_edge_label") or profile["display_name"]),
            "edge_endpoint": edge_endpoint,
            "edge_tls_fingerprint": _fingerprint_for_node(profile),
            "challenge_nonce": challenge_nonce,
            "software_version": SOFTWARE_VERSION,
            "protocol_min": PROTOCOL_MIN,
            "protocol_max": PROTOCOL_MAX,
        }
        reg_status, reg_body, _ = await fetch_peer_json(
            center_endpoint,
            "/api/v1/replication/pair/register",
            method="POST",
            json_body=reg_payload,
            expected_fingerprint=center_fp,
        )
        if reg_status >= 400:
            err = (reg_body.get("error") or {}) if isinstance(reg_body, dict) else {}
            raise AppError(502, str(err.get("code") or "CENTER_REGISTER_FAILED"), str(err.get("message") or "Center registration failed."))

        machine_token = str(reg_body.get("machine_token") or "")
        credential_id = UUID(str(reg_body["credential_id"]))
        key_version = int(reg_body.get("key_version") or 1)
        if not machine_token:
            raise AppError(502, "CENTER_REGISTER_FAILED", "Center did not issue a machine credential.")

        # Step C: persist local EDGE_TO_CENTER trust atomically
        await _sync_tx(session, lock_key=74200203)
        cfg = get_settings()
        enc = encrypt_secret(cfg.data_key, machine_token)
        export_scope = dict(invite.get("export_scope_json") or {"mode": "ALL"})
        now2 = utcnow()
        await execute(
            session,
            """
            INSERT INTO peer_trust (
                id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
                peer_role, peer_label, peer_endpoint, peer_tls_fingerprint, credential_id, key_version,
                encrypted_token, scopes_json, export_scope_json, sync_paused, state, created_at, updated_at
            )
            VALUES (
                :id, :tenant_id, NULL, 'EDGE_TO_CENTER', :peer_id, :peer_tid,
                'CENTER', :peer_label, :peer_ep, :peer_fp, :cred_id, :kver,
                :enc, '["replication"]'::jsonb, CAST(:scope AS jsonb), FALSE, 'ACTIVE', :now, :now
            )
            """,
            {
                "id": uuid4(),
                "tenant_id": local_tenant,
                "peer_id": center_inst_id,
                "peer_tid": center_tenant_id,
                "peer_label": center_label,
                "peer_ep": center_endpoint,
                "peer_fp": center_fp,
                "cred_id": credential_id,
                "kver": key_version,
                "enc": enc,
                "scope": json.dumps(export_scope),
                "now": now2,
            },
        )
        await execute(
            session,
            "UPDATE pairing_sessions SET state = 'CONFIRMED', completed_at = :now, updated_at = :now WHERE request_id = :id",
            {"id": invite["request_id"], "now": now2},
        )
        await session.commit()

        # Step D: authenticate back to Center `/pair/complete` using the issued machine credential
        comp_status, comp_body, _ = await fetch_peer_json(
            center_endpoint,
            "/api/v1/replication/pair/complete",
            method="POST",
            json_body={"request_id": str(req_id), "origin_installation_id": str(profile["installation_id"])},
            headers={"Authorization": f"Bearer {machine_token}"},
            expected_fingerprint=center_fp,
        )
        if comp_status >= 400:
            err = (comp_body.get("error") or {}) if isinstance(comp_body, dict) else {}
            raise AppError(502, str(err.get("code") or "PAIR_COMPLETE_FAILED"), str(err.get("message") or "Completion check failed."))
        try:
            from factorix.application.replication.catalog_export import push_catalog_snapshot_from_edge

            await push_catalog_snapshot_from_edge(session)
        except Exception:
            pass
        return {"status": "CONFIRMED", "origin_installation_id": str(profile["installation_id"]), "fleet_installation_id": comp_body.get("fleet_installation_id")}
    except Exception:
        # Release invite reservation cleanly if registration did not complete (unless CONFIRMED)
        await execute(
            session,
            "UPDATE pairing_sessions SET state = 'OPEN', reserved_at = NULL, updated_at = :now WHERE request_id = :id AND state = 'RESERVED'",
            {"id": invite["request_id"], "now": utcnow()},
        )
        await session.commit()
        raise


def _issue_center_trust_params(
    *,
    tenant_id: UUID,
    fleet_id: UUID,
    origin_inst_id: UUID,
    origin_tenant_id: UUID,
    label: str,
    edge_endpoint: str,
    edge_fp: str,
    software_version: str,
    pmin: int,
    pmax: int,
) -> tuple[str, UUID, dict[str, Any]]:
    raw_token = new_token()
    cred_id = uuid4()
    params = {
        "fleet_id": fleet_id,
        "tenant_id": tenant_id,
        "origin_inst_id": origin_inst_id,
        "origin_tenant_id": origin_tenant_id,
        "label": label,
        "edge_endpoint": edge_endpoint,
        "edge_fp": edge_fp,
        "sw": software_version,
        "pmin": pmin,
        "pmax": pmax,
        "cred_id": cred_id,
        "token_hash": hash_token(raw_token),
    }
    return raw_token, cred_id, params


async def handle_pair_register(session: AsyncSession, body: dict[str, Any]) -> dict[str, Any]:
    """Center handler for Edge's outbound `POST /api/v1/replication/pair/register`."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "CENTER":
        raise AppError(403, "ROLE_NOT_SUPPORTED", "Only a CENTER installation registers peers.")

    req_id = UUID(str(body["request_id"]))
    nonce = str(body.get("challenge_nonce") or "").strip()
    origin_inst_id = UUID(str(body["origin_installation_id"]))
    origin_tenant_id = UUID(str(body["origin_tenant_id"]))
    label = validate_display_name(str(body.get("label") or "Edge Node"))
    edge_endpoint = validate_peer_https_url(str(body["edge_endpoint"]), field_name="edge_endpoint")
    edge_fp = normalize_fingerprint(str(body["edge_tls_fingerprint"]), field_name="edge_tls_fingerprint")
    assert edge_fp is not None
    pmin = int(body.get("protocol_min") or 1)
    pmax = int(body.get("protocol_max") or 1)
    if pmax < PROTOCOL_MIN or pmin > PROTOCOL_MAX:
        raise AppError(422, "INCOMPATIBLE_VERSION", "Unsupported protocol version.")

    pairing_tenant = await fetch_one(
        session,
        "SELECT tenant_id FROM pairing_sessions WHERE request_id = :id AND direction = 'CENTER_PAIR_REQUEST'",
        {"id": req_id},
    )
    if pairing_tenant is not None:
        await lock_replica_peer(session, tenant_id=pairing_tenant["tenant_id"], origin_installation_id=origin_inst_id)
    await _sync_tx(session, lock_key=74200204)
    sess = await fetch_one(session, "SELECT * FROM pairing_sessions WHERE request_id = :id AND direction = 'CENTER_PAIR_REQUEST'", {"id": req_id})
    if sess is None or sess["state"] not in {"OPEN", "RESERVED", "REGISTERED"}:
        raise AppError(409, "INVALID_PAIRING_SESSION", "Pairing request is invalid or no longer active.")
    if sess["expires_at"] <= utcnow():
        raise AppError(409, "PAIRING_EXPIRED", "Pairing request has expired.")
    if not secrets.compare_digest(str(sess["challenge_nonce"]), nonce):
        raise AppError(401, "INVALID_CHALLENGE", "Pairing challenge mismatch.")

    tenant_id = as_uuid(sess["tenant_id"])
    existing_fleet = await fetch_one(
        session,
        "SELECT * FROM fleet_installations WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_id, "oid": origin_inst_id},
    )
    if existing_fleet is not None and str(existing_fleet["origin_tenant_id"]) != str(origin_tenant_id) and str(existing_fleet["enrollment_state"]) != "REVOKED":
        raise AppError(409, "IDENTITY_CONFLICT", "Cloned installation ID with conflicting origin tenant detected; revoke old binding or clone with a fresh identity.")

    now = utcnow()
    fleet_id = as_uuid(existing_fleet["id"]) if existing_fleet is not None else uuid4()
    raw_token, cred_id, p = _issue_center_trust_params(
        tenant_id=tenant_id,
        fleet_id=fleet_id,
        origin_inst_id=origin_inst_id,
        origin_tenant_id=origin_tenant_id,
        label=label,
        edge_endpoint=edge_endpoint,
        edge_fp=edge_fp,
        software_version=str(body.get("software_version") or "unknown"),
        pmin=pmin,
        pmax=pmax,
    )

    if existing_fleet is None:
        await execute(
            session,
            """
            INSERT INTO fleet_installations (
                id, tenant_id, origin_installation_id, origin_tenant_id, label,
                peer_endpoint, tls_fingerprint, software_version, protocol_min, protocol_max,
                enrollment_state, link_status, runtime_health, sync_state, version, created_at, updated_at
            )
            VALUES (
                :fleet_id, :tenant_id, :origin_inst_id, :origin_tenant_id, :label,
                :edge_endpoint, :edge_fp, :sw, :pmin, :pmax,
                'REGISTERED', 'PAIRING', 'UNKNOWN', 'INITIAL_SYNC', 1, :now, :now
            )
            """,
            {**p, "now": now},
        )
    else:
        await execute(
            session,
            """
            UPDATE fleet_installations
            SET label = :label, peer_endpoint = :edge_endpoint, tls_fingerprint = :edge_fp,
                software_version = :sw, protocol_min = :pmin, protocol_max = :pmax,
                enrollment_state = 'REGISTERED', link_status = 'PAIRING',
                health_summary_json = health_summary_json - '_center_history',
                revoked_at = NULL, version = version + 1, updated_at = :now
            WHERE id = :fleet_id
            """,
            {**p, "now": now},
        )

    await execute(
        session,
        """
        UPDATE peer_trust SET state = 'REVOKED', revoked_at = :now, updated_at = :now
        WHERE fleet_installation_id = :fleet_id AND state IN ('ACTIVE', 'ROTATING')
        """,
        {"fleet_id": fleet_id, "now": now},
    )
    await execute(
        session,
        """
        INSERT INTO peer_trust (
            id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
            peer_role, peer_label, peer_endpoint, peer_tls_fingerprint, credential_id, key_version,
            token_hash, scopes_json, state, created_at, updated_at
        )
        VALUES (
            :id, :tenant_id, :fleet_id, 'CENTER_TO_EDGE', :origin_inst_id, :origin_tenant_id,
            'EDGE', :label, :edge_endpoint, :edge_fp, :cred_id, 1,
            :token_hash, '["replication"]'::jsonb, 'ACTIVE', :now, :now
        )
        """,
        {"id": uuid4(), **p, "now": now},
    )
    await execute(
        session,
        "UPDATE pairing_sessions SET state = 'REGISTERED', peer_installation_id = :oid, updated_at = :now WHERE request_id = :id",
        {"id": req_id, "oid": origin_inst_id, "now": now},
    )
    return {
        "fleet_installation_id": str(fleet_id),
        "credential_id": str(cred_id),
        "key_version": 1,
        "machine_token": raw_token,
        "center_installation_id": str(profile["installation_id"]),
        "center_tenant_id": str(tenant_id),
    }


async def handle_outbound_register(session: AsyncSession, body: dict[str, Any]) -> dict[str, Any]:
    """Center handler for Edge-initiated alternate flow (`POST /api/v1/replication/pair/outbound-register`)."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "CENTER":
        raise AppError(403, "ROLE_NOT_SUPPORTED", "Only a CENTER installation accepts Edge outbound invites.")

    center_tenant = await _tenant_id_of_node(session)
    pairing_code = str(body.get("pairing_code") or "").strip()
    origin_inst_id = UUID(str(body["origin_installation_id"]))
    origin_tenant_id = UUID(str(body["origin_tenant_id"]))
    label = validate_display_name(str(body.get("label") or "Edge Node"))
    edge_endpoint = validate_peer_https_url(str(body.get("edge_endpoint") or f"https://edge-{str(origin_inst_id)[:8]}:8443"), field_name="edge_endpoint")
    edge_fp = normalize_fingerprint(str(body["edge_tls_fingerprint"]), field_name="edge_tls_fingerprint")
    assert edge_fp is not None
    if str(origin_inst_id) == str(profile["installation_id"]):
        raise AppError(422, "SELF_PAIRING_NOT_ALLOWED", "Self-pairing is forbidden.")

    await lock_replica_peer(session, tenant_id=center_tenant, origin_installation_id=origin_inst_id)
    await _sync_tx(session, lock_key=74200205)
    now = utcnow()
    invite = await fetch_one(
        session,
        """
        SELECT * FROM pairing_sessions
        WHERE tenant_id = :tid AND direction = 'CENTER_INVITE' AND state = 'OPEN'
        ORDER BY created_at DESC LIMIT 1
        """,
        {"tid": center_tenant},
    )
    if invite is None:
        raise AppError(409, "NO_ACTIVE_INVITE", "No open Center pairing code exists.")
    if invite["expires_at"] <= now:
        await execute(session, "UPDATE pairing_sessions SET state = 'EXPIRED', updated_at = :now WHERE request_id = :id", {"id": invite["request_id"], "now": now})
        await session.commit()
        raise AppError(409, "PAIRING_CODE_EXPIRED", "Pairing code has expired.")
    if int(invite["failed_attempts"]) >= int(invite["max_attempts"]):
        raise AppError(429, "PAIRING_LOCKED", "Pairing code locked due to failed attempts.")
    if not tokens_equal(str(invite["code_hash"]), pairing_code):
        attempts = int(invite["failed_attempts"]) + 1
        st = "FAILED" if attempts >= int(invite["max_attempts"]) else "OPEN"
        await execute(session, "UPDATE pairing_sessions SET failed_attempts = :a, state = :st, updated_at = :now WHERE request_id = :id", {"id": invite["request_id"], "a": attempts, "st": st, "now": now})
        await session.commit()
        raise AppError(429 if st == "FAILED" else 401, "PAIRING_LOCKED" if st == "FAILED" else "INVALID_PAIRING_CODE", "Pairing code is invalid.")

    existing_fleet = await fetch_one(
        session,
        "SELECT * FROM fleet_installations WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": center_tenant, "oid": origin_inst_id},
    )
    if existing_fleet is not None and str(existing_fleet["origin_tenant_id"]) != str(origin_tenant_id) and str(existing_fleet["enrollment_state"]) != "REVOKED":
        raise AppError(409, "IDENTITY_CONFLICT", "Conflicting origin tenant for installation ID.")

    fleet_id = as_uuid(existing_fleet["id"]) if existing_fleet is not None else uuid4()
    raw_token, cred_id, p = _issue_center_trust_params(
        tenant_id=center_tenant,
        fleet_id=fleet_id,
        origin_inst_id=origin_inst_id,
        origin_tenant_id=origin_tenant_id,
        label=label,
        edge_endpoint=edge_endpoint,
        edge_fp=edge_fp,
        software_version=str(body.get("software_version") or "unknown"),
        pmin=int(body.get("protocol_min") or 1),
        pmax=int(body.get("protocol_max") or 1),
    )

    if existing_fleet is None:
        await execute(
            session,
            """
            INSERT INTO fleet_installations (
                id, tenant_id, origin_installation_id, origin_tenant_id, label,
                peer_endpoint, tls_fingerprint, software_version, protocol_min, protocol_max,
                enrollment_state, link_status, runtime_health, sync_state, version, created_at, updated_at
            )
            VALUES (
                :fleet_id, :tenant_id, :origin_inst_id, :origin_tenant_id, :label,
                :edge_endpoint, :edge_fp, :sw, :pmin, :pmax,
                'REGISTERED', 'PAIRING', 'UNKNOWN', 'INITIAL_SYNC', 1, :now, :now
            )
            """,
            {**p, "now": now},
        )
    else:
        await execute(
            session,
            """
            UPDATE fleet_installations
            SET label = :label, peer_endpoint = :edge_endpoint, tls_fingerprint = :edge_fp,
                enrollment_state = 'REGISTERED', link_status = 'PAIRING', revoked_at = NULL,
                version = version + 1, updated_at = :now
            WHERE id = :fleet_id
            """,
            {**p, "now": now},
        )

    await execute(session, "UPDATE peer_trust SET state = 'REVOKED', revoked_at = :now WHERE fleet_installation_id = :fid AND state IN ('ACTIVE', 'ROTATING')", {"fid": fleet_id, "now": now})
    await execute(
        session,
        """
        INSERT INTO peer_trust (
            id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
            peer_role, peer_label, peer_endpoint, peer_tls_fingerprint, credential_id, key_version,
            token_hash, scopes_json, state, created_at, updated_at
        )
        VALUES (
            :id, :tenant_id, :fleet_id, 'CENTER_TO_EDGE', :origin_inst_id, :origin_tenant_id,
            'EDGE', :label, :edge_endpoint, :edge_fp, :cred_id, 1,
            :token_hash, '["replication"]'::jsonb, 'ACTIVE', :now, :now
        )
        """,
        {"id": uuid4(), **p, "now": now},
    )
    await execute(
        session,
        "UPDATE pairing_sessions SET state = 'REGISTERED', peer_installation_id = :oid, updated_at = :now WHERE request_id = :id",
        {"id": invite["request_id"], "oid": origin_inst_id, "now": now},
    )
    return {
        "request_id": str(invite["request_id"]),
        "fleet_installation_id": str(fleet_id),
        "credential_id": str(cred_id),
        "key_version": 1,
        "machine_token": raw_token,
        "center_installation_id": str(profile["installation_id"]),
        "center_tenant_id": str(center_tenant),
        "center_label": str(profile["display_name"]),
    }


async def handle_pair_complete(session: AsyncSession, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Center authenticated completion handler (`POST /api/v1/replication/pair/complete`)."""
    req_id = UUID(str(body["request_id"]))
    fleet_id = peer["fleet_installation_id"]
    if fleet_id is None:
        raise AppError(409, "FLEET_NOT_BOUND", "Peer trust is missing fleet binding.")

    await lock_replica_peer_for_fleet(
        session,
        tenant_id=peer["tenant_id"],
        fleet_id=fleet_id,
        origin_installation_id=peer.get("origin_installation_id"),
    )
    await _sync_tx(session, lock_key=74200206)
    now = utcnow()
    await execute(
        session,
        """
        UPDATE fleet_installations
        SET enrollment_state = 'CONFIRMED', link_status = 'ONLINE', last_seen_at = :now, updated_at = :now
        WHERE id = :fid AND tenant_id = :tid
        """,
        {"fid": fleet_id, "tid": peer["tenant_id"], "now": now},
    )
    await execute(
        session,
        """
        INSERT INTO edge_mounts (id, tenant_id, fleet_installation_id, origin_installation_id, status, version, created_at, updated_at)
        VALUES (:id, :tid, :fid, :oid, 'UNBOUND', 1, :now, :now)
        ON CONFLICT (tenant_id, fleet_installation_id) DO NOTHING
        """,
        {"id": uuid4(), "tid": peer["tenant_id"], "fid": fleet_id, "oid": peer["origin_installation_id"], "now": now},
    )
    await execute(
        session,
        "UPDATE pairing_sessions SET state = 'CONFIRMED', completed_at = :now, updated_at = :now WHERE request_id = :id AND tenant_id = :tid",
        {"id": req_id, "tid": peer["tenant_id"], "now": now},
    )
    return {"status": "CONFIRMED", "fleet_installation_id": str(fleet_id)}


async def connect_to_center(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    center_url: str,
    expected_fingerprint: str,
    pairing_code: str,
    edge_endpoint: str | None = None,
    export_scope: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Alternate Edge-initiated flow (`POST /api/v1/sync/connect`)."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        raise AppError(403, "ROLE_NOT_SUPPORTED", "Only EDGE nodes connect to a Center.")
    active = await fetch_one(session, "SELECT id FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1", {})
    if active is not None:
        raise AppError(409, "ALREADY_PAIRED", "Disconnect current Center before connecting to a new one.")

    center_https = validate_peer_https_url(center_url, field_name="center_url")
    exp_fp = normalize_fingerprint(expected_fingerprint)
    assert exp_fp is not None
    clean_code = (pairing_code or "").strip()
    if not clean_code:
        raise AppError(422, "PAIRING_CODE_REQUIRED", "Pairing code is required.")
    scope = _validate_export_scope(export_scope)
    resolve_and_check_target(center_https, field_name="center_url")

    id_status, id_body, _ = await fetch_peer_json(center_https, "/api/v1/replication/identity", expected_fingerprint=exp_fp, max_bytes=65536)
    if id_status >= 400 or str(id_body.get("role") or "").upper() != "CENTER":
        raise AppError(422, "WRONG_PEER_ROLE", "Target node is not configured as Center.")
    if str(id_body.get("installation_id")) == str(profile["installation_id"]):
        raise AppError(422, "SELF_PAIRING_NOT_ALLOWED", "Self-pairing is forbidden.")

    edge_adv = edge_endpoint or profile.get("advertised_endpoint") or f"https://edge-{str(profile['installation_id'])[:8]}:8443"
    reg_status, reg_body, _ = await fetch_peer_json(
        center_https,
        "/api/v1/replication/pair/outbound-register",
        method="POST",
        json_body={
            "pairing_code": clean_code,
            "origin_installation_id": str(profile["installation_id"]),
            "origin_tenant_id": str(tenant_id),
            "label": str(profile["display_name"]),
            "edge_endpoint": validate_peer_https_url(str(edge_adv)),
            "edge_tls_fingerprint": _fingerprint_for_node(profile),
            "software_version": SOFTWARE_VERSION,
            "protocol_min": PROTOCOL_MIN,
            "protocol_max": PROTOCOL_MAX,
        },
        expected_fingerprint=exp_fp,
    )
    if reg_status >= 400:
        err = (reg_body.get("error") or {}) if isinstance(reg_body, dict) else {}
        raise AppError(reg_status if reg_status in {401, 409, 422, 429} else 502, str(err.get("code") or "PAIR_FAILED"), str(err.get("message") or "Center rejected pairing."))

    machine_token = str(reg_body["machine_token"])
    await _sync_tx(session, lock_key=74200207)
    cfg = get_settings()
    now = utcnow()
    await execute(
        session,
        """
        INSERT INTO peer_trust (
            id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
            peer_role, peer_label, peer_endpoint, peer_tls_fingerprint, credential_id, key_version,
            encrypted_token, scopes_json, export_scope_json, sync_paused, state, created_at, updated_at
        )
        VALUES (
            :id, :tenant_id, NULL, 'EDGE_TO_CENTER', :peer_id, :peer_tid,
            'CENTER', :peer_label, :peer_ep, :peer_fp, :cred_id, :kver,
            :enc, '["replication"]'::jsonb, CAST(:scope AS jsonb), FALSE, 'ACTIVE', :now, :now
        )
        """,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "peer_id": UUID(str(reg_body["center_installation_id"])),
            "peer_tid": UUID(str(reg_body["center_tenant_id"])),
            "peer_label": str(reg_body.get("center_label") or id_body.get("display_name") or "Center"),
            "peer_ep": center_https,
            "peer_fp": exp_fp,
            "cred_id": UUID(str(reg_body["credential_id"])),
            "kver": int(reg_body.get("key_version") or 1),
            "enc": encrypt_secret(cfg.data_key, machine_token),
            "scope": json.dumps(scope),
            "now": now,
        },
    )
    await audit(session, tenant_id=tenant_id, event_type="EDGE_CONNECTED_TO_CENTER", actor_id=actor_id, entity_type="peer_trust", entity_id=UUID(str(reg_body["credential_id"])), before=None, after={"center_endpoint": center_https}, correlation_id=uuid4().hex)
    await session.commit()

    await fetch_peer_json(
        center_https,
        "/api/v1/replication/pair/complete",
        method="POST",
        json_body={"request_id": reg_body["request_id"], "origin_installation_id": str(profile["installation_id"])},
        headers={"Authorization": f"Bearer {machine_token}"},
        expected_fingerprint=exp_fp,
    )
    try:
        from factorix.application.replication.catalog_export import push_catalog_snapshot_from_edge

        await push_catalog_snapshot_from_edge(session)
    except Exception:
        pass
    return await get_sync_status(session, tenant_id=tenant_id)


async def get_pairing_status(session: AsyncSession, *, tenant_id: UUID, request_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        session,
        """
        SELECT ps.request_id, ps.direction, ps.peer_installation_id, ps.peer_endpoint, ps.peer_tls_fingerprint,
               ps.intended_label, ps.state, ps.error_code, ps.error_message, ps.expires_at, ps.reserved_at, ps.completed_at,
               fi.id AS fleet_installation_id, fi.enrollment_state, fi.link_status
        FROM pairing_sessions ps
        LEFT JOIN fleet_installations fi
          ON fi.tenant_id = ps.tenant_id AND fi.origin_installation_id = ps.peer_installation_id
        WHERE ps.request_id = :id AND ps.tenant_id = :tid
        """,
        {"id": request_id, "tid": tenant_id},
    )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Pairing session not found.")
    return {
        "request_id": str(row["request_id"]),
        "direction": row["direction"],
        "state": row["state"],
        "intended_label": row.get("intended_label"),
        "peer_installation_id": str(row["peer_installation_id"]) if row.get("peer_installation_id") else None,
        "peer_endpoint": row.get("peer_endpoint"),
        "peer_tls_fingerprint": row.get("peer_tls_fingerprint"),
        "fleet_installation_id": str(row["fleet_installation_id"]) if row.get("fleet_installation_id") else None,
        "enrollment_state": row.get("enrollment_state"),
        "link_status": row.get("link_status"),
        "error_code": row.get("error_code"),
        "error_message": row.get("error_message"),
        "expires_at": row["expires_at"],
        "completed_at": row.get("completed_at"),
    }


def _heartbeat_status(last_seen: datetime | None, *, missing: str, active: str) -> str:
    if last_seen is None:
        return missing
    if (utcnow() - last_seen).total_seconds() > HEARTBEAT_OFFLINE_AFTER_S:
        return "OFFLINE"
    return active


def _effective_link_status(row: dict[str, Any]) -> str:
    st = str(row.get("link_status") or "OFFLINE")
    if st in {"REVOKED", "AUTH_ERROR", "INCOMPATIBLE", "PAIRING", "UNPAIRED"}:
        return st
    return _heartbeat_status(row.get("last_seen_at"), missing="OFFLINE", active=st)


def _serialize_fleet_row(row: dict[str, Any]) -> dict[str, Any]:
    from factorix.application.replication.mounts import effective_mount_status

    row = {**row, "link_status": _effective_link_status(row)}
    return {
        "id": str(row["id"]),
        "origin_installation_id": str(row["origin_installation_id"]),
        "origin_tenant_id": str(row["origin_tenant_id"]),
        "label": str(row["label"]),
        "peer_endpoint": str(row["peer_endpoint"]),
        "tls_fingerprint": str(row["tls_fingerprint"]),
        "software_version": str(row["software_version"]),
        "protocol_min": int(row["protocol_min"]),
        "protocol_max": int(row["protocol_max"]),
        "enrollment_state": str(row["enrollment_state"]),
        "link_status": row["link_status"],
        "runtime_health": str(row["runtime_health"]),
        "sync_state": _fleet_sync_state(row),
        "sync_progress": _fleet_sync_progress(row),
        "desired_paused": bool(row.get("desired_paused")),
        "desired_policy_revision": int(row["desired_policy_revision"]),
        "applied_policy_revision": int(row["applied_policy_revision"]),
        "last_seen_at": row.get("last_seen_at"),
        "last_successful_sync_at": row.get("last_successful_sync_at"),
        "last_history_applied_at": None,
        "health_summary": public_summary(row.get("health_summary_json") or {}),
        "version": int(row["version"]),
        "mount_status": effective_mount_status(row.get("mount_status") or "UNBOUND", root_id=row.get("origin_root_id"),
            root_exists=row.get("origin_root_center_id"), parent_id=row.get("center_parent_id"),
            parent_exists=row.get("center_parent_exists")),
        "mount_alias": row.get("mount_alias"),
        "center_parent_id": str(row["center_parent_id"]) if row.get("center_parent_id") else None,
        "origin_root_id": str(row["origin_root_id"]) if row.get("origin_root_id") else None,
        "catalog_revision": int(row.get("catalog_revision") or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "revoked_at": row.get("revoked_at"),
    }


async def list_fleet_edges(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    q: str | None = None,
    link_status: str | None = None,
    sync_state: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    page_limit = max(1, min(int(limit), 200))
    page_offset = max(0, int(offset))
    rows = await fetch_all(
        session,
        f"""
        SELECT fi.*, {FLEET_HAS_PENDING_SQL},
               em.status AS mount_status, em.alias AS mount_alias,
               em.center_parent_id, em.origin_root_id,
               cp.id AS center_parent_exists,
               (SELECT rr.center_id FROM replica_resources rr JOIN replica_identity_map m
                 ON m.tenant_id=rr.tenant_id AND m.center_id=rr.center_id AND m.kind='resource'
                 AND m.origin_installation_id=rr.origin_installation_id AND m.origin_id=rr.origin_id
                WHERE rr.tenant_id=fi.tenant_id AND rr.origin_installation_id=fi.origin_installation_id
                  AND m.origin_tenant_id=fi.origin_tenant_id AND rr.accessible AND rr.status = 'ACTIVE'
                  AND (rr.origin_id=em.origin_root_id OR rr.center_id=em.origin_root_id)
                LIMIT 1) AS origin_root_center_id,
               COALESCE(rcs.applied_revision, 0) AS catalog_revision
        FROM fleet_installations fi
        LEFT JOIN edge_mounts em ON em.fleet_installation_id = fi.id AND em.tenant_id = fi.tenant_id
          AND em.origin_installation_id=fi.origin_installation_id
        LEFT JOIN resources cp ON cp.id=em.center_parent_id AND cp.tenant_id=fi.tenant_id
          AND cp.archived_at IS NULL AND cp.status <> 'ARCHIVED'
        LEFT JOIN replica_catalog_state rcs ON rcs.tenant_id = fi.tenant_id AND rcs.origin_installation_id = fi.origin_installation_id
          AND rcs.origin_tenant_id=fi.origin_tenant_id
        WHERE fi.tenant_id = :tid
        ORDER BY LOWER(fi.label) ASC, fi.id ASC
        """,
        {"tid": tenant_id},
    )
    items = [_serialize_fleet_row(r) for r in rows]
    summary = {
        "total": len(items),
        "online": sum(1 for x in items if x["link_status"] == "ONLINE"),
        "offline": sum(1 for x in items if x["link_status"] == "OFFLINE"),
        "catching_up": sum(1 for x in items if x["sync_state"] in {"INITIAL_SYNC", "CATCHING_UP"}),
        "unknown_progress": sum(1 for x in items if x["sync_progress"] == "UNKNOWN"),
        "transmitting": sum(1 for x in items if x["sync_progress"] == "TRANSMITTING"),
        "revoked": sum(1 for x in items if x["enrollment_state"] == "REVOKED"),
    }

    search = (q or "").strip().lower()
    if search:
        items = [
            x
            for x in items
            if search in x["label"].lower()
            or search in x["peer_endpoint"].lower()
            or search in x["origin_installation_id"].lower()
            or (x["mount_alias"] and search in x["mount_alias"].lower())
        ]
    if link_status:
        want = link_status.strip().upper()
        items = [x for x in items if x["link_status"] == want]
    if sync_state:
        want_sync = sync_state.strip().upper()
        items = [x for x in items if x["sync_state"] == want_sync]

    total_filtered = len(items)
    sliced = items[page_offset : page_offset + page_limit]
    await attach_history(session, tenant_id, sliced, rows)
    return {"items": sliced, "total": total_filtered, "limit": page_limit, "offset": page_offset, "summary": summary}


async def get_fleet_edge(session: AsyncSession, *, tenant_id: UUID, fleet_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        session,
        f"""
        SELECT fi.*, {FLEET_HAS_PENDING_SQL},
               em.status AS mount_status, em.alias AS mount_alias,
               em.center_parent_id, em.origin_root_id,
               cp.id AS center_parent_exists,
               (SELECT rr.center_id FROM replica_resources rr JOIN replica_identity_map m
                 ON m.tenant_id=rr.tenant_id AND m.center_id=rr.center_id AND m.kind='resource'
                 AND m.origin_installation_id=rr.origin_installation_id AND m.origin_id=rr.origin_id
                WHERE rr.tenant_id=fi.tenant_id AND rr.origin_installation_id=fi.origin_installation_id
                  AND m.origin_tenant_id=fi.origin_tenant_id AND rr.accessible AND rr.status = 'ACTIVE'
                  AND (rr.origin_id=em.origin_root_id OR rr.center_id=em.origin_root_id)
                LIMIT 1) AS origin_root_center_id,
               COALESCE(rcs.applied_revision, 0) AS catalog_revision
        FROM fleet_installations fi
        LEFT JOIN edge_mounts em ON em.fleet_installation_id = fi.id AND em.tenant_id = fi.tenant_id
          AND em.origin_installation_id=fi.origin_installation_id
        LEFT JOIN resources cp ON cp.id=em.center_parent_id AND cp.tenant_id=fi.tenant_id
          AND cp.archived_at IS NULL AND cp.status <> 'ARCHIVED'
        LEFT JOIN replica_catalog_state rcs ON rcs.tenant_id = fi.tenant_id AND rcs.origin_installation_id = fi.origin_installation_id
          AND rcs.origin_tenant_id=fi.origin_tenant_id
        WHERE fi.id = :fid AND fi.tenant_id = :tid
        """,
        {"fid": fleet_id, "tid": tenant_id},
    )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Edge installation not found.")
    item = _serialize_fleet_row(row)
    await attach_history(session, tenant_id, [item], [row])
    return item


async def patch_fleet_edge(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    fleet_id: UUID,
    expected_version: int,
    label: str | None = None,
    host: str | None = None,
    port: int | None = None,
) -> dict[str, Any]:
    existing = await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)
    new_label = validate_display_name(label) if label is not None else existing["label"]
    new_ep = existing["peer_endpoint"]
    if host is not None:
        _, new_ep = parse_host_port(host, port or 8443)
        resolve_and_check_target(new_ep, field_name="host")

    now = utcnow()
    updated = await fetch_one(
        session,
        """
        UPDATE fleet_installations
        SET label = :label, peer_endpoint = :ep, version = version + 1, updated_at = :now
        WHERE id = :fid AND tenant_id = :tid AND version = :ver
        RETURNING id
        """,
        {"fid": fleet_id, "tid": tenant_id, "label": new_label, "ep": new_ep, "ver": expected_version, "now": now},
    )
    if updated is None:
        raise AppError(409, "VERSION_CONFLICT", "Edge settings changed concurrently; refresh and retry.")
    await audit(session, tenant_id=tenant_id, event_type="FLEET_EDGE_UPDATED", actor_id=actor_id, entity_type="fleet_installation", entity_id=fleet_id, before={"label": existing["label"], "peer_endpoint": existing["peer_endpoint"]}, after={"label": new_label, "peer_endpoint": new_ep}, correlation_id=uuid4().hex)
    return await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)


async def set_edge_paused_on_center(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    fleet_id: UUID,
    paused: bool,
) -> dict[str, Any]:
    edge = await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)
    await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=edge["origin_installation_id"])
    await _sync_tx(session)
    now = utcnow()
    await execute(
        session,
        "UPDATE fleet_installations SET desired_paused = :p, sync_state = :st, updated_at = :now WHERE id = :fid AND tenant_id = :tid",
        {"p": paused, "st": "PAUSED" if paused else "INITIAL_SYNC", "now": now, "fid": fleet_id, "tid": tenant_id},
    )
    await audit(session, tenant_id=tenant_id, event_type="FLEET_EDGE_PAUSED" if paused else "FLEET_EDGE_RESUMED", actor_id=actor_id, entity_type="fleet_installation", entity_id=fleet_id, before=None, after={"paused": paused}, correlation_id=uuid4().hex)
    return await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)


async def test_fleet_edge_from_center(session: AsyncSession, *, tenant_id: UUID, fleet_id: UUID) -> dict[str, Any]:
    edge = await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)
    status_code, payload, fp = await fetch_peer_json(
        edge["peer_endpoint"],
        "/api/v1/replication/identity",
        expected_fingerprint=edge["tls_fingerprint"],
        max_bytes=65536,
    )
    return {
        "reachable": status_code == 200,
        "tls_verified": fp == edge["tls_fingerprint"],
        "tls_fingerprint": fp,
        "peer": payload,
    }


_ROTATION_LIVE_TRANSPORTS = frozenset({"LEGACY", "WSS_V1"})
_ROTATION_EXPORT_SCOPE_LISTS = (
    "resource_ids",
    "denied_resource_ids",
    "denied_signal_ids",
    "denied_field_paths",
)


def _rotation_invalid(message: str = "Current peer trust is invalid for credential rotation.") -> AppError:
    return AppError(409, "CURRENT_PEER_INVALID", message)


def _rotation_json_value(value: Any, *, field_name: str) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError) as exc:
            raise _rotation_invalid(f"Current peer {field_name} is invalid.") from exc
    return value


def _rotation_scopes_param(trust: dict[str, Any]) -> str:
    scopes = _rotation_json_value(trust.get("scopes_json"), field_name="scopes_json")
    if (
        not isinstance(scopes, list)
        or not scopes
        or any(not isinstance(scope, str) or not scope.strip() for scope in scopes)
    ):
        raise _rotation_invalid("Current peer scopes_json is invalid.")
    try:
        return json.dumps(scopes, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise _rotation_invalid("Current peer scopes_json is invalid.") from exc


def _rotation_export_scope_param(trust: dict[str, Any]) -> str:
    scope = _rotation_json_value(trust.get("export_scope_json"), field_name="export_scope_json")
    if not isinstance(scope, dict) or scope.get("mode") not in ("ALL", "SELECTED"):
        raise _rotation_invalid("Current peer export_scope_json is invalid.")
    for key in _ROTATION_EXPORT_SCOPE_LISTS:
        if key in scope and scope[key] is not None:
            values = scope[key]
            if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
                raise _rotation_invalid("Current peer export_scope_json is invalid.")
    try:
        return json.dumps(scope, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise _rotation_invalid("Current peer export_scope_json is invalid.") from exc


def _rotation_bool(trust: dict[str, Any], field_name: str) -> bool:
    value = trust.get(field_name, False)
    if not isinstance(value, bool):
        raise _rotation_invalid(f"Current peer {field_name} is invalid.")
    return value


def _rotation_utc(value: Any, *, field_name: str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise _rotation_invalid(f"Current peer {field_name} is invalid.") from exc
    if not isinstance(value, datetime):
        raise _rotation_invalid(f"Current peer {field_name} is invalid.")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _same_uuid_value(left: Any, right: Any) -> bool:
    try:
        return UUID(str(left)) == UUID(str(right))
    except (AttributeError, TypeError, ValueError):
        return False


async def rotate_fleet_credential(session: AsyncSession, *, tenant_id: UUID, actor_id: UUID, fleet_id: UUID) -> dict[str, Any]:
    """Mark prior credentials ROTATING and issue new scoped Bearer secret (overlap window)."""
    edge = await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)
    if edge["enrollment_state"] == "REVOKED":
        raise AppError(409, "EDGE_REVOKED", "Cannot rotate credential for a revoked Edge.")
    try:
        locked_origin = UUID(str(edge["origin_installation_id"]))
        locked_origin_tenant = UUID(str(edge["origin_tenant_id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise _rotation_invalid("Edge identity is invalid.") from exc
    await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=str(edge["origin_installation_id"]))
    await _sync_tx(session, lock_key=74200208)
    now = utcnow()
    edge = await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)
    if edge["enrollment_state"] == "REVOKED":
        raise AppError(409, "EDGE_REVOKED", "Cannot rotate credential for a revoked Edge.")
    try:
        fresh_origin = UUID(str(edge["origin_installation_id"]))
        fresh_origin_tenant = UUID(str(edge["origin_tenant_id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise _rotation_invalid("Current Edge identity is invalid.") from exc
    if fresh_origin != locked_origin or fresh_origin_tenant != locked_origin_tenant:
        raise _rotation_invalid("Current Edge identity changed during credential rotation.")
    fresh_label = edge.get("label")
    fresh_endpoint = edge.get("peer_endpoint")
    fresh_fp = edge.get("tls_fingerprint")
    if not all(isinstance(value, str) and value.strip() for value in (fresh_label, fresh_endpoint, fresh_fp)):
        raise _rotation_invalid("Current Edge settings are invalid.")

    trust_rows = await fetch_all(
        session,
        """
        SELECT *
        FROM peer_trust
        WHERE tenant_id = :tid AND fleet_installation_id = :fid AND state IN ('ACTIVE', 'ROTATING')
        ORDER BY id ASC
        FOR UPDATE
        """,
        {"fid": fleet_id, "tid": tenant_id},
    )
    trust_rows = trust_rows or []
    if not trust_rows:
        raise AppError(409, "CURRENT_PEER_MISSING", "No current trust record exists for this Edge.")
    active = [row for row in trust_rows if row.get("state") == "ACTIVE"]
    if not active:
        raise AppError(409, "ROTATION_IN_PROGRESS", "A credential rotation is already in progress for this Edge.")
    if len(active) != 1:
        raise AppError(409, "CURRENT_PEER_AMBIGUOUS", "Multiple current trust records exist for this Edge.")
    trust = active[0]
    if not isinstance(trust, dict):
        raise _rotation_invalid()
    try:
        trust_id = UUID(str(trust.get("id")))
    except (TypeError, ValueError) as exc:
        raise _rotation_invalid() from exc
    if trust.get("credential_id") is None:
        raise _rotation_invalid()
    if not _same_uuid_value(trust.get("tenant_id"), tenant_id) or not _same_uuid_value(trust.get("fleet_installation_id"), fleet_id):
        raise _rotation_invalid()
    if trust.get("revoked_at") is not None:
        raise _rotation_invalid("Current peer trust has been revoked.")
    if str(trust.get("direction") or "") != "CENTER_TO_EDGE" or str(trust.get("peer_role") or "") != "EDGE":
        raise _rotation_invalid()
    if not _same_uuid_value(trust.get("peer_installation_id"), fresh_origin) or not _same_uuid_value(trust.get("peer_tenant_id"), fresh_origin_tenant):
        raise _rotation_invalid("Current peer identity does not match the Edge installation.")
    expires_at = trust.get("expires_at")
    if expires_at is not None and _rotation_utc(expires_at, field_name="expires_at") <= _rotation_utc(now, field_name="now"):
        raise _rotation_invalid("Current peer credential has expired.")
    for predecessor in trust_rows:
        if predecessor is trust or predecessor.get("revoked_at") is not None:
            continue
        old_expiry = predecessor.get("expires_at")
        expired = old_expiry is not None and _rotation_utc(old_expiry, field_name="expires_at") <= now
        same_peer = (
            predecessor.get("direction") == "CENTER_TO_EDGE" and predecessor.get("peer_role") == "EDGE"
            and _same_uuid_value(predecessor.get("peer_installation_id"), fresh_origin)
            and _same_uuid_value(predecessor.get("peer_tenant_id"), fresh_origin_tenant)
        )
        pending = (
            same_peer and trust.get("rotation_state") in ("PENDING_DELIVERY", "DELIVERED")
            and predecessor.get("rotation_state") in ("PENDING_DELIVERY", "DELIVERED")
            and _same_uuid_value(predecessor.get("pending_credential_id"), trust["credential_id"])
            and predecessor.get("pending_key_version") == trust.get("key_version")
        )
        if pending:
            raise AppError(409, "ROTATION_IN_PROGRESS", "A credential rotation is already in progress for this Edge.")
        if not expired:
            raise AppError(409, "CURRENT_PEER_AMBIGUOUS", "Multiple current trust records exist for this Edge.")
    if trust.get("rotation_state") in ("PENDING_DELIVERY", "DELIVERED"):
        raise _rotation_invalid("Current peer rotation has no matching predecessor.")
    transport = trust.get("live_transport")
    if not isinstance(transport, str) or transport not in _ROTATION_LIVE_TRANSPORTS:
        raise _rotation_invalid("Current peer live_transport is invalid.")
    scopes_param = _rotation_scopes_param(trust)
    scope_param = _rotation_export_scope_param(trust)
    local_paused = _rotation_bool(trust, "local_paused")
    center_paused = _rotation_bool(trust, "center_paused")
    security_suspended = _rotation_bool(trust, "security_suspended")
    sync_paused = bool(_rotation_bool(trust, "sync_paused") or local_paused or center_paused or security_suspended)

    overlap_until = now + timedelta(minutes=CREDENTIAL_OVERLAP_MINUTES)
    if expires_at is not None:
        overlap_until = min(overlap_until, _rotation_utc(expires_at, field_name="expires_at"))
    cur = await fetch_one(
        session,
        "SELECT MAX(key_version) AS max_ver FROM peer_trust WHERE fleet_installation_id = :fid AND tenant_id = :tid",
        {"fid": fleet_id, "tid": tenant_id},
    )
    next_ver = int((cur or {}).get("max_ver") or 1) + 1
    await execute(
        session,
        """
        UPDATE peer_trust
        SET state = 'ROTATING', expires_at = LEAST(COALESCE(expires_at, :exp), :exp), updated_at = :now
        WHERE id = :trust_id AND fleet_installation_id = :fid AND tenant_id = :tid AND state = 'ACTIVE'
        """,
        {"trust_id": trust_id, "fid": fleet_id, "tid": tenant_id, "exp": overlap_until, "now": now},
    )
    raw_token = new_token()
    cred_id = uuid4()
    cfg = get_settings()
    pending_enc = encrypt_secret(cfg.data_key, raw_token)
    await execute(
        session,
        """
        UPDATE peer_trust
        SET rotation_state = 'PENDING_DELIVERY',
            pending_encrypted_token = :penc,
            pending_credential_id = :pcid,
            pending_key_version = :pkver,
            updated_at = :now
        WHERE id = :trust_id AND fleet_installation_id = :fid AND tenant_id = :tid AND state = 'ROTATING'
        """,
        {"trust_id": trust_id, "penc": pending_enc, "pcid": cred_id, "pkver": next_ver, "now": now, "fid": fleet_id, "tid": tenant_id},
    )
    await execute(
        session,
        """
        INSERT INTO peer_trust (
            id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
            peer_role, peer_label, peer_endpoint, peer_tls_fingerprint, credential_id, key_version,
            token_hash, scopes_json, export_scope_json, live_transport,
            sync_paused, local_paused, center_paused, security_suspended,
            state, rotation_state, created_at, updated_at
        )
        VALUES (
            :id, :tid, :fid, 'CENTER_TO_EDGE', :oid, :otid,
            'EDGE', :label, :ep, :fp, :cid, :kver,
            :th, CAST(:scopes AS jsonb), CAST(:scope AS jsonb), :transport,
            :sync_paused, :local_paused, :center_paused, :security_suspended,
            'ACTIVE', 'PENDING_DELIVERY', :now, :now
        )
        """,
        {
            "id": uuid4(),
            "tid": tenant_id,
            "fid": fleet_id,
            "oid": fresh_origin,
            "otid": fresh_origin_tenant,
            "label": fresh_label,
            "ep": fresh_endpoint,
            "fp": fresh_fp,
            "cid": cred_id,
            "kver": next_ver,
            "th": hash_token(raw_token),
            "scopes": scopes_param,
            "scope": scope_param,
            "transport": transport,
            "sync_paused": sync_paused,
            "local_paused": local_paused,
            "center_paused": center_paused,
            "security_suspended": security_suspended,
            "now": now,
        },
    )
    await audit(session, tenant_id=tenant_id, event_type="FLEET_CREDENTIAL_ROTATED", actor_id=actor_id, entity_type="fleet_installation", entity_id=fleet_id, before=None, after={"key_version": next_ver, "credential_id": str(cred_id), "rotation_state": "PENDING_DELIVERY"}, correlation_id=uuid4().hex)
    return {"fleet_installation_id": str(fleet_id), "credential_id": str(cred_id), "key_version": next_ver, "overlap_expires_at": overlap_until, "rotation_state": "PENDING_DELIVERY"}


async def confirm_credential_rotation(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Center handler: Edge confirms it persisted & switched to the new credential (EDGE-023, R23)."""
    fid, tid, cred_id = peer.get("fleet_installation_id"), peer["tenant_id"], peer.get("credential_id")
    if not fid or not _same_uuid_value(cred_id, body.get("credential_id")):
        raise AppError(409, "ROTATION_ID_MISMATCH", "Confirmation must use the replacement credential.")
    await lock_replica_peer(session, tenant_id=tid, origin_installation_id=peer["origin_installation_id"])
    await _sync_tx(session, lock_key=74200208)
    params = {"fid": fid, "tid": tid, "cid": cred_id, "id": peer["peer_trust_id"],
              "origin": peer["origin_installation_id"], "otid": peer["origin_tenant_id"],
              "version": peer["key_version"], "now": utcnow()}
    current = await fetch_one(session, """
        SELECT rotation_state FROM peer_trust
        WHERE tenant_id=:tid AND fleet_installation_id=:fid AND id=:id AND credential_id=:cid
          AND peer_installation_id=:origin AND peer_tenant_id=:otid AND key_version=:version
          AND direction='CENTER_TO_EDGE' AND peer_role='EDGE' AND state='ACTIVE'
          AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > :now)
        FOR UPDATE
    """, params)
    if not current or current["rotation_state"] not in ("PENDING_DELIVERY", "CONFIRMED"):
        raise _rotation_invalid("No matching current replacement credential.")
    reply = {"status": "CONFIRMED", "credential_id": str(cred_id)}
    if current["rotation_state"] == "CONFIRMED":
        return reply
    previous = await fetch_all(session, """
        SELECT id FROM peer_trust
        WHERE tenant_id=:tid AND fleet_installation_id=:fid AND state='ROTATING'
          AND direction='CENTER_TO_EDGE' AND peer_role='EDGE' AND revoked_at IS NULL
          AND peer_installation_id=:origin AND peer_tenant_id=:otid
          AND pending_credential_id=:cid AND pending_key_version=:version AND rotation_state='DELIVERED'
        FOR UPDATE
    """, params)
    if len(previous) != 1:
        raise _rotation_invalid("No unique delivered predecessor for this credential.")
    await execute(session, """
        UPDATE peer_trust SET state='REVOKED', revoked_at=:now, rotation_state='CONFIRMED',
            pending_encrypted_token=NULL, updated_at=:now
        WHERE tenant_id=:tid AND fleet_installation_id=:fid AND id=:old_id AND state='ROTATING'
    """, {**params, "old_id": previous[0]["id"]})
    await execute(session, """
        UPDATE peer_trust SET rotation_state='CONFIRMED', updated_at=:now
        WHERE tenant_id=:tid AND fleet_installation_id=:fid AND id=:id AND credential_id=:cid
    """, params)
    return reply


async def revoke_fleet_edge(session: AsyncSession, *, tenant_id: UUID, actor_id: UUID, fleet_id: UUID) -> dict[str, Any]:
    """Immediately revoke Edge trust & tokens on Center while retaining replicated history unless explicitly purged."""
    edge = await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)
    await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=edge["origin_installation_id"])
    await _sync_tx(session, lock_key=74200209)
    now = utcnow()
    await execute(
        session,
        """
        UPDATE fleet_installations
        SET enrollment_state = 'REVOKED', link_status = 'REVOKED', revoked_at = :now, version = version + 1, updated_at = :now,
            health_summary_json = health_summary_json - '_center_history'
        WHERE id = :fid AND tenant_id = :tid
        """,
        {"fid": fleet_id, "tid": tenant_id, "now": now},
    )
    await execute(
        session,
        "UPDATE peer_trust SET state = 'REVOKED', revoked_at = :now, updated_at = :now WHERE fleet_installation_id = :fid AND tenant_id = :tid",
        {"fid": fleet_id, "tid": tenant_id, "now": now},
    )
    await audit(session, tenant_id=tenant_id, event_type="FLEET_EDGE_REVOKED", actor_id=actor_id, entity_type="fleet_installation", entity_id=fleet_id, before={"enrollment_state": edge["enrollment_state"]}, after={"enrollment_state": "REVOKED"}, correlation_id=uuid4().hex)
    return await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=fleet_id)


async def get_sync_status(session: AsyncSession, *, tenant_id: UUID) -> dict[str, Any]:
    profile = await get_profile(session)
    if profile is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Setup required.")
    role = str(profile["role"]).upper()
    open_invite = await fetch_one(
        session,
        """
        SELECT request_id, direction, expires_at, export_scope_json
        FROM pairing_sessions
        WHERE tenant_id = :tid AND direction IN ('EDGE_INVITE', 'CENTER_INVITE') AND state = 'OPEN' AND expires_at > now()
        ORDER BY created_at DESC LIMIT 1
        """,
        {"tid": tenant_id},
    )
    if role == "EDGE":
        trust = await fetch_one(
            session,
            "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
            {},
        )
        export_scope = _validate_export_scope(trust.get("export_scope_json") if trust else None)
        return {
            "role": "EDGE",
            "installation_id": str(profile["installation_id"]),
            "display_name": str(profile["display_name"]),
            "tls_fingerprint": _fingerprint_for_node(profile),
            "paired": trust is not None,
            "paused": bool(trust.get("sync_paused")) if trust else False,
            "local_paused": bool(trust.get("local_paused")) if trust else False,
            "center_paused": bool(trust.get("center_paused")) if trust else False,
            "security_suspended": bool(trust.get("security_suspended")) if trust else False,
            "effective_paused": bool((trust.get("local_paused") or trust.get("center_paused") or trust.get("security_suspended") or trust.get("sync_paused"))) if trust else False,
            "link_status": (
                _heartbeat_status(trust.get("last_heartbeat_at"), missing="PAIRING", active="ONLINE")
                if trust is not None else "UNPAIRED"
            ),
            "center": {
                "installation_id": str(trust["peer_installation_id"]),
                "label": trust.get("peer_label") or "Center",
                "endpoint": trust["peer_endpoint"],
                "tls_fingerprint": trust["peer_tls_fingerprint"],
                "last_heartbeat_at": trust.get("last_heartbeat_at"),
            }
            if trust is not None
            else None,
            "export_scope": export_scope,
            "export_scope_summary": _scope_summary(export_scope),
            "active_invite": {
                "request_id": str(open_invite["request_id"]),
                "expires_at": open_invite["expires_at"],
                "export_scope_summary": _scope_summary(dict(open_invite.get("export_scope_json") or {})),
            }
            if open_invite is not None
            else None,
        }

    fleet = await list_fleet_edges(session, tenant_id=tenant_id, limit=200, offset=0)
    return {
        "role": "CENTER",
        "installation_id": str(profile["installation_id"]),
        "display_name": str(profile["display_name"]),
        "tls_fingerprint": _fingerprint_for_node(profile),
        "summary": fleet["summary"],
        "edges": fleet["items"],
        "active_invite": {
            "request_id": str(open_invite["request_id"]),
            "expires_at": open_invite["expires_at"],
        }
        if open_invite is not None
        else None,
    }


async def update_edge_sharing_scope(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    export_scope: dict[str, Any],
) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import record_catalog_change

    cleaned = _validate_export_scope(export_scope)
    await _sync_tx(session)
    trust = await fetch_one(
        session,
        """SELECT * FROM peer_trust WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER'
           AND state IN ('ACTIVE', 'ROTATING') ORDER BY key_version DESC LIMIT 1 FOR UPDATE""",
        {"tid": tenant_id},
    )
    if trust is None:
        raise AppError(409, "NOT_PAIRED", "Edge must be paired before updating sharing scope.")
    previous = dict(trust.get("export_scope_json") or {})
    if cleaned == _validate_export_scope(previous):
        return await get_sync_status(session, tenant_id=tenant_id)
    cleaned["scope_revision"] = int(previous.get("scope_revision") or 1) + 1
    # The journal and the local permission change commit together even while offline.
    await record_catalog_change(
        session, tenant_id=tenant_id, entity_kind="catalog_snapshot", entity_id=as_uuid(trust["id"]),
        operation="UPSERT", payload={"scope_revision": cleaned["scope_revision"]},
    )
    await execute(
        session,
        "UPDATE peer_trust SET export_scope_json = CAST(:scope AS jsonb), updated_at = :now WHERE id = :id",
        {"scope": json.dumps(cleaned), "now": utcnow(), "id": trust["id"]},
    )
    await audit(session, tenant_id=tenant_id, event_type="EDGE_SHARING_UPDATED", actor_id=actor_id, entity_type="peer_trust", entity_id=as_uuid(trust["id"]), before=trust.get("export_scope_json"), after=cleaned, correlation_id=uuid4().hex)
    return await get_sync_status(session, tenant_id=tenant_id)


async def set_edge_paused_on_edge(session: AsyncSession, *, tenant_id: UUID, actor_id: UUID, paused: bool) -> dict[str, Any]:
    """Update ONLY `local_paused` on Edge and compute `sync_paused = local_paused OR center_paused OR security_suspended` (EDGE-016)."""
    trust = await fetch_one(session, "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1", {})
    if trust is None:
        raise AppError(409, "NOT_PAIRED", "Edge is not paired to any Center.")
    await _sync_tx(session)
    center_p = bool(trust.get("center_paused"))
    sec_p = bool(trust.get("security_suspended"))
    eff_p = bool(paused) or center_p or sec_p
    await execute(
        session,
        "UPDATE peer_trust SET local_paused = :lp, sync_paused = :ep, updated_at = :now WHERE id = :id",
        {"lp": paused, "ep": eff_p, "now": utcnow(), "id": trust["id"]},
    )
    await audit(session, tenant_id=tenant_id, event_type="EDGE_SYNC_PAUSED" if paused else "EDGE_SYNC_RESUMED", actor_id=actor_id, entity_type="peer_trust", entity_id=as_uuid(trust["id"]), before=None, after={"local_paused": paused, "effective_paused": eff_p}, correlation_id=uuid4().hex)
    return await get_sync_status(session, tenant_id=tenant_id)


async def disconnect_from_center(session: AsyncSession, *, tenant_id: UUID, actor_id: UUID) -> dict[str, Any]:
    """Explicitly disconnect Edge from Center locally; local collection & history stay untouched."""
    trust = await fetch_one(session, "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1", {})
    if trust is None:
        raise AppError(409, "NOT_PAIRED", "Edge is not currently paired to a Center.")
    await _sync_tx(session, lock_key=74200210)
    now = utcnow()
    await execute(
        session,
        "UPDATE peer_trust SET state = 'DISCONNECTED', revoked_at = :now, updated_at = :now WHERE id = :id",
        {"id": trust["id"], "now": now},
    )
    await audit(session, tenant_id=tenant_id, event_type="EDGE_DISCONNECTED", actor_id=actor_id, entity_type="peer_trust", entity_id=as_uuid(trust["id"]), before={"center_endpoint": trust["peer_endpoint"]}, after={"state": "DISCONNECTED"}, correlation_id=uuid4().hex)
    return {"disconnected": True}


async def test_center_connection_from_edge(session: AsyncSession) -> dict[str, Any]:
    trust = await fetch_one(session, "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1", {})
    if trust is None:
        raise AppError(409, "NOT_PAIRED", "Edge is not paired to any Center.")
    status_code, payload, fp = await fetch_peer_json(
        str(trust["peer_endpoint"]),
        "/api/v1/replication/identity",
        expected_fingerprint=str(trust["peer_tls_fingerprint"]),
        max_bytes=65536,
    )
    return {"reachable": status_code == 200, "tls_verified": fp == trust["peer_tls_fingerprint"], "peer": payload}


async def handle_heartbeat(session: AsyncSession, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Center handler for `POST /api/v1/replication/heartbeat` (bounded summary only, never bumps catalog revision)."""
    fleet_id = peer["fleet_installation_id"]
    if fleet_id is None:
        raise AppError(409, "FLEET_NOT_BOUND", "Peer trust lacks fleet row.")
    now = utcnow()
    runtime_health = str(body.get("runtime_health") or "HEALTHY").upper()
    if runtime_health not in {"UNKNOWN", "HEALTHY", "DEGRADED", "UNHEALTHY"}:
        runtime_health = "UNKNOWN"
    summary = {
        "local_connections": int(body.get("local_connections") or 0),
        "healthy_connections": int(body.get("healthy_connections") or 0),
        "local_signals": int(body.get("local_signals") or 0),
        "acquisition_ok": bool(body.get("acquisition_ok", True)),
        "ingestion_ok": bool(body.get("ingestion_ok", True)),
        "local_paused": bool(body.get("local_paused", False)),
        "center_paused": bool(body.get("center_paused", False)),
        "security_suspended": bool(body.get("security_suspended", False)),
        "effective_paused": bool(body.get("effective_paused", False)),
        "axes": dict(body.get("axes") or {}),
    }
    # Bind the issuer statement to the authenticated peer, independently of client-provided axes.
    from factorix.application.replication.external_export import received_export_proof

    version = body.get("software_version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,95}", version):
        version = None
    metadata = summary["axes"].get("metadata_health")
    clock = error_bound(metadata, now)
    if clock is not None:
        summary["clock_bound"] = clock
    proof = received_export_proof(metadata, peer)
    if proof:
        summary["external_export"] = proof
    row = await fetch_one(
        session,
        """
        UPDATE fleet_installations
        SET last_seen_at = :now,
            link_status = 'ONLINE',
            runtime_health = :rh,
            software_version = COALESCE(CAST(:version AS text), software_version),
            -- Preserve the Center-owned pointer in the same row update, even if a
            -- history batch committed after the heartbeat started.
            health_summary_json = CAST(:summary AS jsonb) ||
                CASE WHEN health_summary_json ? '_center_history'
                     THEN jsonb_build_object('_center_history', health_summary_json->'_center_history')
                     ELSE '{}'::jsonb END,
            updated_at = :now
        WHERE id = :fid AND tenant_id = :tid AND enrollment_state <> 'REVOKED'
        RETURNING desired_paused, desired_policy_revision, applied_policy_revision,
                  (SELECT p.policy_hash FROM sync_policies p WHERE p.tenant_id=:tid
                    AND p.origin_installation_id=fleet_installations.origin_installation_id) AS desired_policy_hash
        """,
        {"now": now, "rh": runtime_health, "version": version, "summary": json.dumps(summary), "fid": fleet_id, "tid": peer["tenant_id"]},
    )
    if row is None:
        raise AppError(401, "CREDENTIAL_REVOKED", "Fleet installation was revoked.")

    # Check if there is a pending credential rotation to deliver to Edge over pinned HTTPS (EDGE-023)
    pending_rot: dict[str, Any] | None = None
    rot_row = await fetch_one(
        session,
        """
        UPDATE peer_trust old SET rotation_state='DELIVERED', updated_at=:now
        FROM peer_trust successor
        WHERE old.id=:id AND old.credential_id=:cid AND old.key_version=:version
          AND old.tenant_id=:tid AND old.fleet_installation_id=:fid
          AND old.state='ROTATING' AND old.revoked_at IS NULL
          AND old.direction='CENTER_TO_EDGE' AND old.peer_role='EDGE'
          AND old.expires_at > :now
          AND old.rotation_state IN ('PENDING_DELIVERY', 'DELIVERED') AND old.pending_encrypted_token IS NOT NULL
          AND successor.tenant_id=old.tenant_id AND successor.fleet_installation_id=old.fleet_installation_id
          AND successor.peer_installation_id=old.peer_installation_id AND successor.peer_tenant_id=old.peer_tenant_id
          AND successor.direction=old.direction AND successor.peer_role=old.peer_role
          AND successor.credential_id=old.pending_credential_id AND successor.key_version=old.pending_key_version
          AND successor.state='ACTIVE' AND successor.revoked_at IS NULL
          AND (successor.expires_at IS NULL OR successor.expires_at > :now)
          AND successor.rotation_state='PENDING_DELIVERY'
        RETURNING old.pending_credential_id, old.pending_key_version, old.pending_encrypted_token
        """,
        {"id": peer.get("peer_trust_id"), "cid": peer.get("credential_id"), "version": peer.get("key_version"),
         "fid": fleet_id, "tid": peer["tenant_id"], "now": now},
    )
    if rot_row is not None:
        cfg = get_settings()
        pending_rot = {
            "credential_id": str(rot_row["pending_credential_id"]),
            "key_version": int(rot_row["pending_key_version"]),
            "token": decrypt_secret(cfg.data_key, bytes(rot_row["pending_encrypted_token"])),
        }

    alarm_checkpoint=None
    if body.get("alarm_journal_v1") is True:
        from factorix.application.alarms.replication import checkpoint

        alarm_checkpoint=await checkpoint(session,peer)
    return {
        "alarm_checkpoint":alarm_checkpoint,
        "server_time": now.isoformat().replace("+00:00", "Z"),
        "protocol_min": PROTOCOL_MIN,
        "protocol_max": PROTOCOL_MAX,
        "desired_paused": bool(row["desired_paused"]),
        "desired_policy_revision": int(row["desired_policy_revision"]),
        "applied_policy_revision": int(row["applied_policy_revision"]),
        "desired_policy_hash": row.get("desired_policy_hash") or "",
        "pending_rotation": pending_rot,
        "model_evaluations_v1": True,
    }


async def _sync_heartbeat_policy(
    session: AsyncSession, *, local_tenant: UUID, origin: UUID, trust: dict[str, Any],
    token: str, heartbeat: dict[str, Any],
) -> None:
    """Apply monotonically and acknowledge only committed policy data."""
    from factorix.application.replication.catalog_export import canonical_hash
    from factorix.application.replication.policy import VALID_MODES, validate_policy_payload

    desired = int(heartbeat.get("desired_policy_revision") or 0)
    if desired < 1:
        return
    local = await fetch_one(session, """
        SELECT revision, policy_hash FROM sync_policies
        WHERE tenant_id=:tid AND origin_installation_id=:oid
    """, {"tid": local_tenant, "oid": origin})
    revision = int((local or {}).get("revision") or 0)
    digest = (local or {}).get("policy_hash") or ""
    # Legacy Centers could replace the implicit R1 without incrementing it.
    repair_r1 = desired == revision == 1 and not digest and bool(heartbeat.get("desired_policy_hash"))
    peer = dict(headers={"Authorization": f"Bearer {token}"},
                expected_fingerprint=str(trust["peer_tls_fingerprint"]), timeout_s=5.0)
    endpoint = str(trust["peer_endpoint"])
    if desired > revision or repair_r1:
        status, body, _ = await fetch_peer_json(endpoint, "/api/v1/replication/policy", method="GET", **peer)
        if status != 200 or not isinstance(body, dict):
            return
        revision = body.get("revision")
        mode = body.get("default_mode")
        rules = body.get("rules")
        digest = body.get("policy_hash") or ""
        if (type(revision) is not int or revision < desired or body.get("origin_installation_id") != str(origin)
                or mode not in VALID_MODES or not isinstance(rules, list)
                or not all(isinstance(rule, dict) for rule in rules)):
            raise AppError(409, "INVALID_PEER_POLICY", "Policy identity or revision does not match this Edge.")
        validate_policy_payload(default_mode=mode, rules=rules)
        if digest and digest != canonical_hash({"default_mode": mode, "rules": rules}):
            raise AppError(409, "INVALID_PEER_POLICY", "Policy content does not match its hash.")
        if not digest and (revision != 1 or mode != "LATEST" or rules):
            raise AppError(409, "INVALID_PEER_POLICY", "An explicit policy requires a content hash.")
        await _sync_tx(session)
        installed = await fetch_one(session, """
            INSERT INTO sync_policies (
                id, tenant_id, fleet_installation_id, origin_installation_id, revision, scope_revision,
                default_mode, rules_json, policy_hash, created_at, updated_at
            ) VALUES (:id, :tid, NULL, :oid, :rev, 1, :mode, CAST(:rules AS jsonb), :phash, :now, :now)
            ON CONFLICT (tenant_id, origin_installation_id) DO UPDATE SET
                revision=EXCLUDED.revision, default_mode=EXCLUDED.default_mode, rules_json=EXCLUDED.rules_json,
                policy_hash=EXCLUDED.policy_hash, updated_at=EXCLUDED.updated_at
            WHERE sync_policies.revision < EXCLUDED.revision
               OR (sync_policies.revision=1 AND EXCLUDED.revision=1 AND sync_policies.policy_hash=''
                   AND EXCLUDED.policy_hash <> '')
            RETURNING revision
        """, {"id": uuid4(), "tid": local_tenant, "oid": origin, "rev": revision, "mode": mode,
              "rules": json.dumps(rules), "phash": digest, "now": utcnow()})
        if not installed:
            return
    elif (desired != revision or "applied_policy_revision" not in heartbeat
          or int(heartbeat["applied_policy_revision"]) >= revision):
        return

    # A failed/missing ACK is retried on the next heartbeat, even when the
    # Edge has already installed the desired revision. Do not hold PG locks
    # while waiting for Center to record the ACK.
    await session.commit()
    await fetch_peer_json(endpoint, "/api/v1/replication/policy/ack", method="POST",
                          json_body={"applied_revision": revision, "rejected_rules": [], "policy_hash": digest}, **peer)


async def _shared_gap_counts(
    session: AsyncSession, *, tenant_id: UUID, origin: UUID, trust: dict[str, Any],
    policy: dict[str, Any] | None, signals: list[dict], ancestors: dict,
) -> dict[str, int] | None:
    """Report only permitted, active signal history. Never export sample estimates or identities."""
    from factorix.application.replication.policy import is_record_authorized

    revision = (policy or {}).get("revision")
    if type(revision) is not int or revision < 1 or not signals:
        return None
    # Avoid an unbounded grouping or sort on the heartbeat path. The ledger
    # has no policy index. Above this budget omit the count, never send a
    # partial total or a false zero. Do not expose excluded row counts.
    rows = await fetch_all(session, """
        SELECT mapped_source_id, stream_kind, resolution
        FROM replication_gap_ranges
        WHERE tenant_id = :tid AND origin_installation_id = :origin
          AND (peer_trust_id IS NULL OR peer_trust_id = :peer)
          AND mapped_source_id IS NOT NULL
          AND stream_kind IN ('signal_operational', 'signal_recorded')
        LIMIT 1001
    """, {"tid": tenant_id, "origin": origin, "peer": trust["id"]})
    if len(rows) > 1000:
        return None
    resources = {str(s["id"]): str(s["resource_id"]) if s.get("resource_id") else None for s in signals}

    def shared(sid: str, kind: str) -> bool:
        rid = resources[sid]
        return is_record_authorized(
            stream_kind=kind, source_kind="signal", source_id=sid, resource_id=rid,
            ancestor_resource_ids=ancestors.get(rid, []), policy=policy,
            export_scope=trust.get("export_scope_json") or {"mode": "ALL"},
        )

    candidates = {(str(row["mapped_source_id"]), row["stream_kind"]) for row in rows}
    eligible = {(sid, kind) for sid, kind in candidates if sid in resources and shared(sid, kind)}
    # A zero only has meaning if some signal history is currently shared.
    if not eligible and not any(shared(sid, kind) for sid in resources
                                for kind in ("signal_operational", "signal_recorded")):
        return None
    visible = [row for row in rows if (str(row["mapped_source_id"]), row["stream_kind"]) in eligible]
    return {"revision": revision, "total": len(visible),
            "unresolved": sum(row["resolution"] == "UNRESOLVED" for row in visible)}


_heartbeat_clock = HeartbeatClock()


async def send_edge_heartbeat_once(session: AsyncSession) -> bool:
    """Best-effort Edge->Center heartbeat step: 7-axis health (EDGE-022), 3-state pause (EDGE-016), rotation (EDGE-023)."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return False
    trust = await fetch_one(session, "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1", {})
    if trust is None:
        return False
    cfg = get_settings()
    token = decrypt_secret(cfg.data_key, bytes(trust["encrypted_token"]))
    local_tenant = as_uuid(trust["tenant_id"])
    rt = await fetch_all(session, "SELECT role, health, last_heartbeat FROM collector_runtime_status", {})
    now = utcnow()
    def live_runtime(r):
        return heartbeat_fresh(r.get("last_heartbeat"), now) and str(r.get("health") or "").upper() not in {"DOWN", "OFFLINE"}
    acq_ok = any(r.get("role") == "acquisition" and live_runtime(r) for r in rt)
    ing_ok = any(r.get("role") == "ingestion" and live_runtime(r) for r in rt)

    # 7-Axis Health (EDGE-022): real OT connection health, storage health, sync backlog, metadata rev, data freshness
    conn_stats = await fetch_one(
        session,
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN status = 'ACTIVE' AND health = 'HEALTHY' THEN 1 ELSE 0 END) AS healthy,
               SUM(CASE WHEN status = 'ACTIVE' AND health = 'DEGRADED' THEN 1 ELSE 0 END) AS degraded
        FROM connections WHERE tenant_id = :tid AND status <> 'ARCHIVED'
        """,
        {"tid": local_tenant},
    )
    sig_row = await fetch_one(session, "SELECT COUNT(*) AS c FROM signal_definitions WHERE tenant_id = :tid AND status <> 'ARCHIVED'", {"tid": local_tenant})
    from factorix.application.replication.capture import ALL_STREAMS

    # The pending index covers (tenant, peer, stream, seq). Do not scan the retained outbox
    # on the heartbeat path. This is bounded per-stream head age and stream-head evidence,
    # not an exact event count or global minimum.
    sync_stats = await fetch_one(
        session,
        """
        SELECT MIN(head.created_at) AS oldest_pending,
               COUNT(*) AS pending_streams
        FROM unnest(CAST(:kinds AS text[])) AS kinds(kind)
        CROSS JOIN LATERAL (
            SELECT created_at FROM replication_outbox
            WHERE tenant_id = :tid AND peer_trust_id = :ptid AND stream_kind = kinds.kind
              AND state IN ('READY','IN_FLIGHT','RECEIPTED')
            ORDER BY seq LIMIT 1
        ) AS head
        """,
        {"tid": local_tenant, "ptid": trust["id"], "kinds": sorted(ALL_STREAMS)},
    )
    from factorix.application.live.latest_api import latest_states
    from factorix.application.replication.policy import is_record_authorized, load_resource_ancestors

    # Share only permitted signal freshness, evaluated by the same service as the live UI.
    signals = await fetch_all(session, """SELECT id, resource_id FROM signal_definitions
        WHERE tenant_id=:tid AND status='ACTIVE'""", {"tid": local_tenant})
    ancestors = await load_resource_ancestors(session, local_tenant)
    effective_policy = await fetch_one(session, """SELECT * FROM sync_policies
        WHERE tenant_id=:tid AND origin_installation_id=:origin""", {"tid": local_tenant, "origin": profile["installation_id"]})
    allowed = [as_uuid(x["id"]) for x in signals if is_record_authorized(
        stream_kind="latest_signal", source_kind="signal", source_id=str(x["id"]),
        resource_id=str(x["resource_id"]) if x.get("resource_id") else None,
        ancestor_resource_ids=ancestors.get(str(x.get("resource_id")), []),
        export_scope=trust.get("export_scope_json") or {"mode": "ALL"}, policy=effective_policy)]
    evaluated = []
    for offset in range(0,len(allowed),200):
        evaluated.extend(await latest_states(session, local_tenant, allowed[offset:offset+200]))
    fresh_stats = {
        "good_cnt": sum(r.get("effective_status") == "GOOD" and r.get("freshness") == "FRESH" for r in evaluated),
        "bad_cnt": sum(r.get("effective_status") == "BAD" or r.get("freshness") == "STALE" for r in evaluated),
        "source_good_cnt": sum(r.get("source_quality") == "GOOD" for r in evaluated),
        "delayed_cnt": sum(r.get("freshness") == "DELAYED" for r in evaluated),
        "no_data_cnt": max(0,len(allowed)-len(evaluated)),
    }
    total_conns = int((conn_stats or {}).get("total") or 0)
    healthy_conns = int((conn_stats or {}).get("healthy") or 0) if acq_ok else 0
    degraded_conns = int((conn_stats or {}).get("degraded") or 0)
    local_p = bool(trust.get("local_paused"))
    center_p = bool(trust.get("center_paused"))
    sec_p = bool(trust.get("security_suspended"))
    eff_p = local_p or center_p or sec_p

    td_ok = False
    if cfg.tdengine_dsn:
        from factorix.modules.history_repository import get_history_provider

        try:
            history = get_history_provider()
            client = getattr(history, "client", None) or getattr(history, "td", None)
            if client is not None:
                td_ok = bool(await asyncio.wait_for(client.ping(), timeout=2.0))
        except Exception:
            td_ok = False

    oldest_pending = (sync_stats or {}).get("oldest_pending")
    pending_streams = _optional_nonneg_int((sync_stats or {}).get("pending_streams"))
    pending_bytes = _optional_nonneg_int(trust.get("pending_outbox_bytes"))

    from factorix.application.replication.external_export import owner_export_proof

    export_proof = await owner_export_proof(session, local_tenant, as_uuid(profile["installation_id"]), trust)
    axes = {
        "link_health": "ONLINE",
        "runtime_health": {"acquisition_ok": acq_ok, "ingestion_ok": ing_ok},
        "ot_connection_health": {"total": total_conns, "healthy": healthy_conns, "degraded": degraded_conns},
        "storage_health": {"postgres_ok": True, "tdengine_ok": td_ok},
        "sync_health": {
            "pending_outbox": 0 if pending_streams == 0 else None,
            "pending_bytes": pending_bytes,
            "pending_streams": pending_streams,
            "quarantined": None,
            "oldest_pending_s": max(0.0, (now - oldest_pending).total_seconds()) if oldest_pending is not None else None,
        },
        "metadata_health": {"pushed_catalog_rev": int(trust.get("last_pushed_catalog_rev") or 0),
                            "external_export": export_proof},
        "data_freshness": {
            "good_signals": int((fresh_stats or {}).get("good_cnt") or 0),
            "stale_or_bad_signals": int((fresh_stats or {}).get("bad_cnt") or 0),
            "no_data_signals": int((fresh_stats or {}).get("no_data_cnt") or 0),
            "source_good_signals": int((fresh_stats or {}).get("source_good_cnt") or 0),
            "delayed_signals": int((fresh_stats or {}).get("delayed_cnt") or 0),
        },
    }
    if not eff_p:
        gaps = await _shared_gap_counts(
            session, tenant_id=local_tenant, origin=as_uuid(profile["installation_id"]),
            trust=trust, policy=effective_policy, signals=signals, ancestors=ancestors,
        )
        if gaps is not None:
            axes["sync_health"]["signal_history_gaps"] = gaps
    body = {
        "runtime_health": "HEALTHY" if (acq_ok and ing_ok and degraded_conns == 0) else "DEGRADED",
        "local_connections": total_conns,
        "healthy_connections": healthy_conns,
        "local_signals": int((sig_row or {}).get("c") or 0),
        "acquisition_ok": acq_ok,
        "ingestion_ok": ing_ok,
        "local_paused": local_p,
        "center_paused": center_p,
        "security_suspended": sec_p,
        "effective_paused": eff_p,
        "axes": axes,
    }
    body["alarm_journal_v1"]=True
    peer_generation = (str(trust["id"]), int(trust.get("key_version") or 0))
    body["software_version"] = SOFTWARE_VERSION
    timing: tuple[float, datetime] | None = None

    def stamp_clock() -> None:
        nonlocal timing
        timing = monotonic(), utcnow()
        axes["metadata_health"]["clock"] = _heartbeat_clock.evidence(peer_generation, timing[1])

    status_code, hb_body, _ = await fetch_peer_json(
        str(trust["peer_endpoint"]),
        "/api/v1/replication/heartbeat",
        method="POST",
        json_body=body,
        before_send=stamp_clock,
        headers={"Authorization": f"Bearer {token}"},
        expected_fingerprint=str(trust["peer_tls_fingerprint"]),
        timeout_s=5.0,
    )
    if status_code == 200:
        now = utcnow()
        if timing is not None:
            started, sent = timing
            _heartbeat_clock.record(peer_generation, sent, started, now, hb_body.get("server_time"))
        # EDGE-016: Center updates ONLY `center_paused`; NEVER overwrites Edge admin's `local_paused`!
        desired_paused = bool(hb_body.get("desired_paused"))
        new_eff = local_p or desired_paused or sec_p
        await execute(
            session,
            "UPDATE peer_trust SET center_paused = :cp, sync_paused = :ep, last_heartbeat_at = :now WHERE id = :id",
            {"cp": desired_paused, "ep": new_eff, "now": now, "id": trust["id"]},
        )

        # Commit the replacement before asking Center to retire the old credential.
        if trust.get("rotation_state") == "DELIVERED":
            cid = str(trust["credential_id"])
            status, confirmation, _ = await fetch_peer_json(
                str(trust["peer_endpoint"]), "/api/v1/replication/credential/confirm",
                method="POST", json_body={"credential_id": cid},
                headers={"Authorization": f"Bearer {token}"},
                expected_fingerprint=str(trust["peer_tls_fingerprint"]), timeout_s=5.0,
            )
            if (status == 200 and isinstance(confirmation, dict) and confirmation.get("status") == "CONFIRMED"
                    and _same_uuid_value(confirmation.get("credential_id"), cid)):
                await execute(session, """
                    UPDATE peer_trust SET rotation_state='CONFIRMED', updated_at=:now
                    WHERE id=:id AND tenant_id=:tid AND direction='EDGE_TO_CENTER' AND state IN ('ACTIVE','ROTATING')
                      AND revoked_at IS NULL AND rotation_state='DELIVERED' AND credential_id=:cid AND key_version=:version
                """, {"id": trust["id"], "tid": local_tenant, "cid": trust["credential_id"],
                      "version": trust["key_version"], "now": now})
        else:
            pending = hb_body.get("pending_rotation")
            if isinstance(pending, dict):
                raw, version = pending.get("token"), pending.get("key_version")
                try:
                    cid = UUID(str(pending.get("credential_id")))
                except ValueError as exc:
                    raise _rotation_invalid("Malformed replacement credential identity.") from exc
                if (not isinstance(raw, str) or not raw.strip() or type(version) is not int
                        or version <= trust["key_version"] or _same_uuid_value(cid, trust["credential_id"])):
                    raise _rotation_invalid("Invalid replacement credential version.")
                changed = await fetch_one(session, """
                    UPDATE peer_trust SET encrypted_token=:enc, credential_id=:cid, key_version=:version,
                        rotation_state='DELIVERED', updated_at=:now
                    WHERE id=:id AND tenant_id=:tid AND direction='EDGE_TO_CENTER' AND state IN ('ACTIVE','ROTATING')
                      AND revoked_at IS NULL AND credential_id=:old_id AND key_version=:old_version
                    RETURNING id
                """, {"id": trust["id"], "tid": local_tenant, "old_id": trust["credential_id"],
                      "old_version": trust["key_version"], "enc": encrypt_secret(cfg.data_key, raw),
                      "cid": cid, "version": version, "now": now})
                if changed is None:
                    raise _rotation_invalid("Edge credential changed during delivery.")

        await _sync_heartbeat_policy(
            session, local_tenant=local_tenant, origin=as_uuid(profile["installation_id"]),
            trust=trust, token=token, heartbeat=hb_body,
        )
        if not new_eff and not hb_body.get("pending_rotation"):
            from factorix.application.fleet.transfer import Work

            model_proof=export_proof if hb_body.get("model_evaluations_v1") is True else None
            checkpoint=hb_body.get("alarm_checkpoint")
            if model_proof or isinstance(checkpoint,dict):
                session.info["fx_optional_peer_transfer"]=Work(local_tenant,trust["id"],trust["key_version"],model_proof,
                                                              checkpoint if isinstance(checkpoint,dict) else None)
        return True
    return False


async def mark_stale_edges_offline(session: AsyncSession) -> int:
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "CENTER":
        return 0
    cutoff = utcnow() - timedelta(seconds=HEARTBEAT_OFFLINE_AFTER_S)
    rows = await fetch_all(
        session,
        """
        UPDATE fleet_installations
        SET link_status = 'OFFLINE', updated_at = :now
        WHERE link_status = 'ONLINE' AND enrollment_state = 'CONFIRMED'
          AND (last_seen_at IS NULL OR last_seen_at < :cutoff)
        RETURNING id
        """,
        {"now": utcnow(), "cutoff": cutoff},
    )
    return len(rows)
