"""Opaque, expiring keyset cursors for one application, query and catalog revision."""

from __future__ import annotations

import base64
import hashlib
import json
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.integration_access.contracts import Principal
from factorix.modules.common import fetch_one
from factorix.platform.errors import AppError
from factorix.platform.security import new_fernet
from factorix.platform.settings import get_settings


async def catalog_snapshot(session: AsyncSession, tenant: UUID) -> str:
    # Use compact metadata/control-plane revisions. Never query live samples or cache an authorization decision.
    row = await fetch_one(session, """
        SELECT (SELECT current_revision FROM replica_catalog_revision WHERE tenant_id=:tid) AS local,
          (SELECT jsonb_agg(jsonb_build_array(origin_installation_id,origin_tenant_id,scope_revision,applied_revision)
                   ORDER BY origin_installation_id) FROM replica_catalog_state WHERE tenant_id=:tid) AS mirrors,
          (SELECT jsonb_agg(jsonb_build_array(origin_installation_id,origin_tenant_id,current_epoch)
                   ORDER BY origin_installation_id,origin_tenant_id) FROM replica_origin_epochs WHERE tenant_id=:tid) AS epochs,
          (SELECT jsonb_agg(jsonb_build_array(origin_installation_id,revision,scope_revision)
                   ORDER BY origin_installation_id) FROM sync_policies WHERE tenant_id=:tid) AS policies,
          (SELECT jsonb_agg(jsonb_build_array(id, key_version,export_scope_json)
                   ORDER BY id) FROM peer_trust WHERE tenant_id=:tid AND direction='CENTER_TO_EDGE'
                   AND state IN ('ACTIVE','ROTATING') AND revoked_at IS NULL
                   AND (expires_at IS NULL OR expires_at>now())) AS trusts,
          (SELECT md5(string_agg(concat_ws('/',peer_trust_id,origin_installation_id,origin_tenant_id,origin_epoch,
                       source_kind,source_id,policy_revision), ',' ORDER BY peer_trust_id,origin_installation_id,
                       origin_tenant_id,origin_epoch,source_kind,source_id,policy_revision))
             FROM replica_external_export_grants WHERE tenant_id=:tid AND allow_external_export) AS grants
    """, {"tid": tenant})
    return _digest(row)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def context(principal: Principal, path: str, filters: dict, snapshot: str) -> str:
    return _digest(["factorix-data-api-v1", str(principal.tenant_id), str(principal.installation_id),
                    str(principal.application_id), principal.scope_revision, path, filters, snapshot])


def encode(after: UUID, binding: str) -> str:
    payload = json.dumps(["factorix-data-api-v1-cursor", binding, str(after)]).encode()
    return new_fernet(get_settings().data_key).encrypt(payload).decode("ascii")


def decode(cursor: str, binding: str) -> UUID:
    try:
        encoded = cursor.encode("ascii")
        if base64.urlsafe_b64encode(base64.b64decode(encoded, altchars=b"-_", validate=True)) != encoded:
            raise ValueError("invalid cursor encoding")
        payload = new_fernet(get_settings().data_key).decrypt(encoded, ttl=900)
        tag, claimed, after = json.loads(payload)
        if tag != "factorix-data-api-v1-cursor" or claimed != binding:
            raise ValueError("different cursor context")
        return UUID(after)
    except (InvalidToken, UnicodeError, ValueError, TypeError) as exc:
        raise AppError(409, "INVALID_CURSOR", "The catalog or request changed. Restart at the first page.") from exc


def admin_context(tenant: UUID, installation: UUID, actor: UUID, kind: str, owner: bool,
                  q: str, limit: int, snapshot: str) -> str:
    return _digest(["factorix-admin-v1", str(tenant), str(installation), str(actor), kind, owner, q, limit, snapshot])
