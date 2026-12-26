"""Manage integration credentials and check current permissions before each disclosure."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID, uuid4

from factorix.platform.errors import AppError
from factorix.platform.security import hash_token, new_token, tokens_equal

from .contracts import AccessRepository, Application, Credential, IssuedKey, Principal, Scope, Target

_TOKEN = re.compile(r"fx_app_([a-f0-9]{32})\.[A-Za-z0-9_-]{43}")


def _unauthorized() -> AppError:
    return AppError(401, "INTEGRATION_UNAUTHORIZED", "Invalid or inactive application credential.")


def require_active_credential(
    *, enabled: bool, issued_at: datetime, expires_at: datetime, revoked_at: datetime | None, now: datetime,
) -> None:
    """Apply the same inclusive start and exclusive expiry at login and immediately before disclosure."""
    if enabled is not True or revoked_at is not None or not issued_at <= now < expires_at:
        raise _unauthorized()


def token_key_id(token: str) -> UUID:
    """Extract only the lookup identifier; authentication still requires the current credential."""
    match = _TOKEN.fullmatch(token) if isinstance(token, str) else None
    if match is None:
        raise _unauthorized()
    return UUID(hex=match[1])


def _conflict() -> AppError:
    return AppError(409, "INTEGRATION_CONFLICT", "Application or credential changed. Reload before retrying.")


def _issue(application_id: UUID, now: datetime, expires_at: datetime) -> tuple[Credential, IssuedKey]:
    if not isinstance(expires_at, datetime) or expires_at.utcoffset() is None or expires_at <= now:
        raise AppError(422, "INVALID_EXPIRY", "A future expiry with a timezone is required.")
    expiry = expires_at.astimezone(timezone.utc)
    key_id = uuid4()
    prefix = f"fx_app_{key_id.hex}"
    token = f"{prefix}.{new_token()}"
    credential = Credential(key_id, application_id, hash_token(token), now, expiry)
    return credential, IssuedKey(application_id, key_id, prefix, expiry, token)


class IntegrationAccess:
    """Caller authorizes administrative operations and resolves source policy in the same transaction."""

    def __init__(
        self, repository: AccessRepository, tenant_id: UUID, installation_id: UUID,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.repository = repository
        self.tenant_id = tenant_id
        self.installation_id = installation_id
        self.clock = clock

    def _now(self) -> datetime:
        now = self.clock()
        if now.utcoffset() is None:
            raise ValueError("Integration clock requires a timezone.")
        return now.astimezone(timezone.utc)

    async def _application(self, application_id: UUID) -> Application:
        app = await self.repository.get_application(application_id)
        if (
            app is None or app.id != application_id or app.tenant_id != self.tenant_id
            or app.installation_id != self.installation_id
        ):
            raise _unauthorized()
        return app

    async def create(self, name: str, scope: Scope, expires_at: datetime, description: str = "") -> IssuedKey:
        if (
            not isinstance(name, str) or not name.strip() or len(name) > 160 or not name.isprintable()
            or not isinstance(description, str) or len(description) > 2000 or "\0" in description
        ):
            raise AppError(422, "INVALID_APPLICATION", "Invalid application name or description.")
        scope.validate_for(self.installation_id)
        app = Application(uuid4(), self.tenant_id, self.installation_id, name.strip(), description, True, 1, scope)
        credential, issued = _issue(app.id, self._now(), expires_at)
        await self.repository.create(app, credential)
        return issued

    async def change_scope(self, application_id: UUID, scope: Scope) -> Application:
        scope.validate_for(self.installation_id)
        app = await self._application(application_id)
        updated = replace(app, scope=scope, scope_revision=app.scope_revision + 1)
        if not await self.repository.update_scope(updated, app.scope_revision):
            raise _conflict()
        return updated

    async def set_enabled(self, application_id: UUID, enabled: bool) -> Application:
        if type(enabled) is not bool:
            raise AppError(422, "INVALID_APPLICATION", "Expected a boolean enabled flag.")
        app = await self._application(application_id)
        if app.enabled == enabled:
            return app
        updated = replace(app, enabled=enabled, scope_revision=app.scope_revision + 1)
        if not await self.repository.set_enabled(updated, app.scope_revision):
            raise _conflict()
        return updated

    async def issue(self, application_id: UUID, expires_at: datetime) -> IssuedKey:
        app = await self._application(application_id)
        if not app.enabled:
            raise _conflict()
        credential, issued = _issue(app.id, self._now(), expires_at)
        if not await self.repository.issue(credential, app.scope_revision):
            raise _conflict()
        return issued

    async def rotate(self, application_id: UUID, key_id: UUID, expires_at: datetime) -> IssuedKey:
        app = await self._application(application_id)
        if not app.enabled:
            raise _conflict()
        now = self._now()
        credential, issued = _issue(app.id, now, expires_at)
        if not await self.repository.rotate(credential, key_id, app.scope_revision, now):
            raise _conflict()
        return issued

    async def revoke(self, application_id: UUID, key_id: UUID) -> None:
        app = await self._application(application_id)
        if not await self.repository.revoke(app.id, key_id, self._now()):
            raise _conflict()

    async def _current(self, credential: Credential) -> Application:
        app = await self._application(credential.application_id)
        require_active_credential(
            enabled=app.enabled, issued_at=credential.issued_at, expires_at=credential.expires_at,
            revoked_at=credential.revoked_at, now=self._now(),
        )
        return app

    async def authenticate(self, token: str) -> Principal:
        key_id = token_key_id(token)
        credential = await self.repository.get_credential(key_id)
        if credential is None or credential.id != key_id or not tokens_equal(credential.verifier, token):
            raise _unauthorized()
        app = await self._current(credential)
        await self.repository.mark_used(key_id, self._now())
        return Principal(app.id, key_id, app.tenant_id, app.installation_id, app.scope_revision)

    async def revalidate(self, principal: Principal) -> Application:
        """Recheck a trusted in-process principal, including for streams, cursors and queued work."""
        credential = await self.repository.get_credential(principal.key_id)
        if credential is None or credential.id != principal.key_id:
            raise _unauthorized()
        app = await self._current(credential)
        if principal != Principal(app.id, credential.id, app.tenant_id, app.installation_id, app.scope_revision):
            raise _unauthorized()
        return app

    async def authorize(self, principal: Principal, permission: str, target: Target) -> None:
        app = await self.revalidate(principal)
        if not target.allowed_by(app, permission):
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
