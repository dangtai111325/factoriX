"""Transaction-scoped PostgreSQL adapter. The request commits audit and access changes together."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import execute, execute_rowcount, fetch_all, fetch_one, jsonb
from factorix.platform.errors import AppError

from .contracts import Application, Credential, Principal, Scope
from .service import IntegrationAccess, require_active_credential


def _application(row: dict) -> Application:
    return Application(
        id=row["id"], tenant_id=row["tenant_id"], installation_id=row["installation_id"],
        name=row["name"], description=row["description"], enabled=row["enabled"],
        scope_revision=row["scope_revision"], scope=Scope.from_dict(row["scope_json"]),
    )


class PostgresAccess:
    """Lock application before keys on administrative writes to serialize disable, issue and rotation."""

    def __init__(self, session: AsyncSession, tenant_id: UUID, installation_id: UUID, role: str):
        self.session = session
        self.tenant_id = tenant_id
        self.installation_id = installation_id
        self.role = role

    def _params(self, **values) -> dict:
        return dict(values, tenant=self.tenant_id, installation=self.installation_id)

    async def _find(self, application_id: UUID, *, lock: bool) -> Application | None:
        sql = """
            SELECT * FROM integration_applications
            WHERE id=:id AND tenant_id=:tenant AND installation_id=:installation
        """
        row = await fetch_one(self.session, sql + (" FOR UPDATE" if lock else ""), self._params(id=application_id))
        return _application(row) if row else None

    async def get_application(self, application_id: UUID) -> Application | None:
        return await self._find(application_id, lock=False)

    async def get_application_for_update(self, application_id: UUID) -> Application | None:
        return await self._find(application_id, lock=True)

    async def list_applications(self) -> list[Application]:
        rows = await fetch_all(self.session, """
            SELECT * FROM integration_applications
            WHERE tenant_id=:tenant AND installation_id=:installation ORDER BY created_at DESC, id
        """, self._params())
        return [_application(row) for row in rows]

    async def list_credentials(self, application_id: UUID) -> list[Credential]:
        rows = await fetch_all(self.session, """
            SELECT k.* FROM integration_credentials k JOIN integration_applications a ON a.id=k.application_id
            WHERE k.application_id=:app AND a.tenant_id=:tenant AND a.installation_id=:installation
            ORDER BY k.issued_at DESC, k.id
        """, self._params(app=application_id))
        return [Credential(**row) for row in rows]

    async def get_credential(self, key_id: UUID) -> Credential | None:
        row = await fetch_one(self.session, """
            SELECT k.* FROM integration_credentials k JOIN integration_applications a ON a.id=k.application_id
            WHERE k.id=:key AND a.tenant_id=:tenant AND a.installation_id=:installation
        """, self._params(key=key_id))
        return Credential(**row) if row else None

    async def _insert_key(self, key: Credential) -> None:
        await execute(self.session, """
            INSERT INTO integration_credentials (id, application_id, verifier, issued_at, expires_at)
            VALUES (:id, :app, :verifier, :issued, :expires)
        """, dict(id=key.id, app=key.application_id, verifier=key.verifier,
                  issued=key.issued_at, expires=key.expires_at))

    async def create(self, application: Application, credential: Credential) -> None:
        if (application.tenant_id, application.installation_id, application.id) != (
            self.tenant_id, self.installation_id, credential.application_id
        ):
            raise ValueError("Incorrect credential owner")
        await execute(self.session, """
            INSERT INTO integration_applications
              (id, tenant_id, installation_id, name, description, enabled, scope_revision, scope_json)
            VALUES (:id, :tenant, :installation, :name, :description, :enabled, :revision, CAST(:scope AS jsonb))
        """, self._params(id=application.id, name=application.name, description=application.description,
                          enabled=application.enabled, revision=application.scope_revision,
                          scope=jsonb(application.scope.to_dict())))
        await self._insert_key(credential)

    async def update_scope(self, application: Application, expected_revision: int) -> bool:
        return await execute_rowcount(self.session, """
            UPDATE integration_applications SET scope_json=CAST(:scope AS jsonb),
                scope_revision=scope_revision+1, updated_at=now()
            WHERE id=:id AND tenant_id=:tenant AND installation_id=:installation AND scope_revision=:rev
        """, self._params(id=application.id, scope=jsonb(application.scope.to_dict()), rev=expected_revision)) == 1

    async def set_enabled(self, application: Application, expected_revision: int) -> bool:
        changed = await execute_rowcount(self.session, """
            UPDATE integration_applications SET enabled=:enabled, scope_revision=scope_revision+1, updated_at=now()
            WHERE id=:id AND tenant_id=:tenant AND installation_id=:installation AND scope_revision=:rev
        """, self._params(id=application.id, enabled=application.enabled, rev=expected_revision))
        if changed and not application.enabled:
            await execute(self.session, """
                UPDATE integration_credentials SET revoked_at=clock_timestamp()
                WHERE application_id=:id AND revoked_at IS NULL
            """, {"id": application.id})
        return changed == 1

    async def _locked_enabled(self, key: Credential, expected_revision: int) -> bool:
        app = await self.get_application_for_update(key.application_id)
        return app is not None and app.enabled and app.scope_revision == expected_revision

    async def issue(self, credential: Credential, expected_revision: int) -> bool:
        if not await self._locked_enabled(credential, expected_revision):
            return False
        await self._insert_key(credential)
        return True

    async def rotate(self, credential: Credential, old_key_id: UUID, expected_revision: int, now: datetime) -> bool:
        if not await self._locked_enabled(credential, expected_revision):
            return False
        retired = await execute_rowcount(self.session, """
            UPDATE integration_credentials SET revoked_at=:now
            WHERE application_id=:app AND id=:key AND revoked_at IS NULL
              AND issued_at<=:now AND expires_at>:now
        """, dict(app=credential.application_id, key=old_key_id, now=now))
        if not retired:
            return False
        await self._insert_key(credential)
        return True

    async def revoke(self, application_id: UUID, key_id: UUID, now: datetime) -> bool:
        return await execute_rowcount(self.session, """
            UPDATE integration_credentials k SET revoked_at=:now
            FROM integration_applications a
            WHERE a.id=k.application_id AND a.tenant_id=:tenant AND a.installation_id=:installation
              AND k.id=:key AND k.application_id=:app AND k.revoked_at IS NULL
        """, self._params(now=now, key=key_id, app=application_id)) == 1

    async def mark_used(self, key_id: UUID, now: datetime) -> None:
        # Avoid a hot row and WAL write on every read. Bound the timestamp lag to one minute.
        await execute(self.session, """
            UPDATE integration_credentials k SET last_used_at=:now
            FROM integration_applications a
            WHERE a.id=k.application_id AND a.tenant_id=:tenant AND a.installation_id=:installation
              AND k.id=:key AND k.revoked_at IS NULL AND a.enabled
              AND (k.last_used_at IS NULL OR k.last_used_at < CAST(:now AS timestamptz) - interval '1 minute')
        """, self._params(key=key_id, now=now))


def _service(session: AsyncSession, row: dict) -> IntegrationAccess:
    repo = PostgresAccess(session, row["tenant_id"], row["installation_id"], row["role"])
    return IntegrationAccess(repo, repo.tenant_id, repo.installation_id)


async def access_for_admin(session: AsyncSession, tenant_id: UUID) -> IntegrationAccess:
    row = await fetch_one(session, """
        SELECT t.id AS tenant_id, p.installation_id, p.role
        FROM tenants t CROSS JOIN installation_profile p
        WHERE t.id=:tenant AND t.status='ACTIVE' AND p.singleton_id=1
    """, {"tenant": tenant_id})
    if not row:
        raise AppError(403, "FORBIDDEN", "An active installation and tenant are required.")
    return _service(session, row)


async def revalidate_stream(session: AsyncSession, principal: Principal) -> None:
    """Recheck an authenticated principal in one snapshot, without caching a grant or reading its payload.

    The point reader owns source authorization. A change in application scope invalidates the
    entire previous projection. Check time after the query so pool waits count towards expiry.
    """
    row = await fetch_one(session, """
        SELECT a.enabled, k.issued_at, k.expires_at, k.revoked_at
        FROM integration_credentials k JOIN integration_applications a ON a.id=k.application_id
        JOIN installation_profile p ON p.installation_id=a.installation_id AND p.singleton_id=1
        JOIN tenants t ON t.id=a.tenant_id AND t.status='ACTIVE'
        WHERE k.id=:key AND a.id=:app AND a.tenant_id=:tenant
          AND a.installation_id=:installation AND a.scope_revision=:revision
    """, dict(key=principal.key_id, app=principal.application_id, tenant=principal.tenant_id,
              installation=principal.installation_id, revision=principal.scope_revision))
    if not row:
        raise AppError(401, "INTEGRATION_UNAUTHORIZED", "Invalid or inactive application credential.")
    require_active_credential(**row, now=datetime.now(timezone.utc))


async def access_for_key(session: AsyncSession, key_id: UUID) -> IntegrationAccess:
    """Find the local owner by public key identifier. The caller still verifies the full bearer token."""
    row = await fetch_one(session, """
        SELECT a.tenant_id, p.installation_id, p.role
        FROM integration_credentials k JOIN integration_applications a ON a.id=k.application_id
        JOIN installation_profile p ON p.installation_id=a.installation_id
        JOIN tenants t ON t.id=a.tenant_id AND t.status='ACTIVE'
        WHERE k.id=:key AND p.singleton_id=1
    """, {"key": key_id})
    if not row:
        raise AppError(401, "INTEGRATION_UNAUTHORIZED", "Invalid or inactive application credential.")
    return _service(session, row)
