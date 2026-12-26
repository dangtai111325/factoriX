"""Immediate, deny-only notification after the Edge commits a withdrawal.

The ordinary catalog remains the durable repair path. A timeout never undoes
the local decision, and a successful acknowledgement is sent only after the
Center commits its denial. A replay cannot grant access or undo a newer grant.
"""

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet.endpoint_policy import fetch_peer_json
from factorix.modules.common import execute, fetch_one
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret
from factorix.platform.settings import get_settings

WITHDRAW_PATH = "/api/v1/replication/external-export/withdraw"


class Withdrawal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_kind: Literal["asset", "signal", "model_field", "model_result"]
    source_id: UUID
    additional_signal_ids: list[UUID] = Field(default_factory=list, max_length=99)
    catalog_revision: int = Field(strict=True, ge=1, le=2**63 - 1)
    origin_epoch: int = Field(strict=True, ge=1, le=2**63 - 1)

    @model_validator(mode="after")
    def distinct_signals(self):
        ids = [self.source_id, *self.additional_signal_ids]
        if len(set(ids)) != len(ids) or (self.additional_signal_ids and self.source_kind != "signal"):
            raise ValueError("Only distinct signals may share a withdrawal.")
        return self


@dataclass(frozen=True)
class Recipient:
    endpoint: str
    fingerprint: str
    encrypted_token: bytes = field(repr=False)

    async def notify(self, change: Withdrawal) -> bool:
        try:
            token = decrypt_secret(get_settings().data_key, self.encrypted_token)
            status, body, _ = await fetch_peer_json(
                self.endpoint, WITHDRAW_PATH, method="POST", json_body=change.model_dump(mode="json", exclude_defaults=True),
                expected_fingerprint=self.fingerprint, headers={"Authorization": f"Bearer {token}"},
                max_bytes=2048, timeout_s=2.0,
            )
        except (AppError, OSError, ValueError):
            return False
        return status == 200 and body.get("blocked") is True and body.get("revision") == change.catalog_revision


async def recipient(session: AsyncSession, tenant: UUID, center: UUID) -> Recipient | None:
    row = await fetch_one(session, """
        SELECT peer_endpoint,peer_tls_fingerprint,encrypted_token FROM peer_trust
         WHERE tenant_id=:tenant AND peer_installation_id=:center AND direction='EDGE_TO_CENTER'
           AND peer_role='CENTER' AND state='ACTIVE' AND NOT security_suspended AND revoked_at IS NULL
           AND (expires_at IS NULL OR expires_at>now()) ORDER BY key_version DESC LIMIT 1
    """, {"tenant": tenant, "center": center})
    if not row or not row["peer_tls_fingerprint"]:
        return None
    return Recipient(row["peer_endpoint"], row["peer_tls_fingerprint"], bytes(row["encrypted_token"]))


async def block_on_center(session: AsyncSession, peer: dict, change: Withdrawal) -> dict:
    # Identity is provided solely by the machine-auth dependency, never by the request body.
    args = {"tenant": peer["tenant_id"], "origin": peer["origin_installation_id"],
            "otid": peer["origin_tenant_id"], "trust": peer["peer_trust_id"], "key": peer["key_version"],
            "epoch": change.origin_epoch, "kind": change.source_kind, "sources": [change.source_id, *change.additional_signal_ids]}
    row = await fetch_one(session, """
        SELECT s.external_export_snapshot_revision AS revision
          FROM replica_catalog_state s
          JOIN replica_origin_epochs e USING (tenant_id,origin_installation_id,origin_tenant_id)
          JOIN peer_trust p ON p.tenant_id=s.tenant_id AND p.peer_installation_id=s.origin_installation_id
               AND p.peer_tenant_id=s.origin_tenant_id AND p.id=:trust AND p.key_version=:key
               AND p.direction='CENTER_TO_EDGE' AND p.state='ACTIVE' AND p.revoked_at IS NULL
         WHERE s.tenant_id=:tenant AND s.origin_installation_id=:origin AND s.origin_tenant_id=:otid
           AND e.current_epoch=:epoch FOR UPDATE OF s
    """, args)
    if not row:
        raise AppError(409, "EXPORT_CONTEXT_CHANGED", "Peer or catalog generation changed.")
    scope = """tenant_id=:tenant AND origin_installation_id=:origin AND origin_tenant_id=:otid
        AND peer_trust_id=:trust AND peer_key_version=:key AND origin_epoch=:epoch
        AND source_kind=:kind AND source_id=ANY(CAST(:sources AS uuid[]))"""
    if (row["revision"] or 0) < change.catalog_revision:
        await execute(session, "DELETE FROM replica_external_export_grants WHERE " + scope, args)
        # Any earlier snapshot must remain unable to repopulate this grant. The
        # next authenticated snapshot at the withdrawal revision can install normally.
        await execute(session, """
            UPDATE replica_catalog_state SET external_export_snapshot_revision=:floor,
                   external_export_snapshot_digest='deny'
             WHERE tenant_id=:tenant AND origin_installation_id=:origin AND origin_tenant_id=:otid
        """, {**args, "floor": change.catalog_revision - 1})
    remaining = await fetch_one(session, "SELECT 1 FROM replica_external_export_grants WHERE " + scope, args)
    return {"blocked": not remaining, "revision": change.catalog_revision}
