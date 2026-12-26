"""Exercise the real application transaction and tenant boundary on disposable PostgreSQL."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.integration_access import Grant, Scope
from factorix.application.integration_access.postgres import access_for_admin, access_for_key, revalidate_stream
from factorix.platform.errors import AppError


@pytest.mark.asyncio
async def test_application_identity_lifecycle_is_tenant_bound_and_atomic():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            # Use the existing profile if a previous integration test initialized it.
            await session.execute(text("""
                INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                VALUES (1, :installation, 'EDGE', 'Synthetic') ON CONFLICT (singleton_id) DO NOTHING
            """), {"installation": uuid4()})
            tenant, other = uuid4(), uuid4()
            for tid in (tenant, other):
                await session.execute(text("""
                    INSERT INTO tenants (id, code, display_name, created_at)
                    VALUES (:tenant, :code, 'Temporary application tenant', now())
                """), {"tenant": tid, "code": tid.hex})
            owner = await access_for_admin(session, tenant)
            outsider = await access_for_admin(session, other)
            source = Grant(owner.installation_id, "signal", uuid4())
            scope = Scope(frozenset({"signals.read"}), frozenset({source}))
            expiry = datetime.now(timezone.utc) + timedelta(hours=1)
            issued = await owner.create("MES", scope, expiry)
            app_id = issued.application_id
            assert await outsider.repository.get_application(app_id) is None
            assert await outsider.repository.list_credentials(app_id) == []
            assert await outsider.repository.get_credential(issued.key_id) is None
            assert not await outsider.repository.revoke(app_id, issued.key_id, datetime.now(timezone.utc))
            api = await access_for_key(session, issued.key_id)
            principal = await api.authenticate(issued.token)
            await revalidate_stream(session, principal)
            for invalid in (
                replace(principal, tenant_id=other), replace(principal, installation_id=uuid4()),
                replace(principal, application_id=uuid4()), replace(principal, key_id=uuid4()),
            ):
                with pytest.raises(AppError, match="Invalid or inactive"):
                    await revalidate_stream(session, invalid)
            stored = await api.repository.get_credential(issued.key_id)
            assert stored.last_used_at and stored.verifier != issued.token
            app = await api.revalidate(principal)
            assert app.scope == scope
            replacement_scope = replace(scope, permissions=frozenset({"signals.read", "values.read"}))
            updated = await owner.change_scope(app_id, replacement_scope)
            assert updated.scope_revision == 2
            assert not await owner.repository.update_scope(app, 1)
            with pytest.raises(AppError, match="Invalid or inactive"):
                await api.revalidate(principal)
            with pytest.raises(AppError, match="Invalid or inactive"):
                await revalidate_stream(session, principal)
            current = await api.authenticate(issued.token)
            assert current.scope_revision == 2
            await revalidate_stream(session, current)
            rotated = await owner.rotate(app_id, issued.key_id, expiry)
            with pytest.raises(AppError):
                await api.authenticate(issued.token)
            with pytest.raises(AppError, match="Invalid or inactive"):
                await revalidate_stream(session, current)
            rotated_principal = await api.authenticate(rotated.token)
            with pytest.raises(AppError):
                await owner.rotate(app_id, issued.key_id, expiry)
            assert len(await owner.repository.list_credentials(app_id)) == 2
            concurrent = await owner.issue(app_id, expiry)
            await owner.set_enabled(app_id, False)
            with pytest.raises(AppError, match="Invalid or inactive"):
                await revalidate_stream(session, rotated_principal)
            await owner.set_enabled(app_id, True)
            for key in (rotated, concurrent):
                with pytest.raises(AppError):
                    await api.authenticate(key.token)
            fresh = await owner.issue(app_id, expiry)
            renewed = await api.authenticate(fresh.token)
            await revalidate_stream(session, renewed)
            await owner.revoke(app_id, fresh.key_id)
            with pytest.raises(AppError):
                await api.authenticate(fresh.token)
            with pytest.raises(AppError, match="Invalid or inactive"):
                await revalidate_stream(session, renewed)
            assert all(key.revoked_at for key in await owner.repository.list_credentials(app_id))
            await session.rollback()
    finally:
        await engine.dispose()
