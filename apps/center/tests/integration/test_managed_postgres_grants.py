"""Real PostgreSQL 17 managed-profile contract (run against a disposable synthetic database).

Enable with FACTORIX_MANAGED_TEST_DB=1 and explicit URLs:
  FACTORIX_MANAGED_TEST_APP_URL / FACTORIX_MANAGED_TEST_MIGRATION_URL / FACTORIX_MANAGED_TEST_ADMIN_URL.
The disposable runner must have applied 002_managed_roles.sql, migrated as the migrator, and applied
003_managed_grants.sql.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import pytest

from factorix.platform.schema_guard import SchemaIncompatibleError, expected_schema_heads, verify_schema

pytestmark = pytest.mark.skipif(
    os.environ.get("FACTORIX_MANAGED_TEST_DB") != "1",
    reason="managed PostgreSQL integration requires explicit disposable database URLs",
)

APP_DSN = os.environ.get("FACTORIX_MANAGED_TEST_APP_URL", "")
MIGRATION_DSN = os.environ.get("FACTORIX_MANAGED_TEST_MIGRATION_URL", "")
ADMIN_DSN = os.environ.get("FACTORIX_MANAGED_TEST_ADMIN_URL", "")


def test_schema_verify_success_and_mismatch_refusal() -> None:
    head = expected_schema_heads()[0]
    assert verify_schema(APP_DSN) == head

    async def corrupt() -> str:
        conn = await asyncpg.connect(MIGRATION_DSN)
        try:
            old = await conn.fetchval("SELECT version_num FROM alembic_version")
            await conn.execute("UPDATE alembic_version SET version_num = '0025_protocol_driver_framework'")
            return str(old)
        finally:
            await conn.close()

    async def restore(old: str) -> None:
        conn = await asyncpg.connect(MIGRATION_DSN)
        try:
            await conn.execute("UPDATE alembic_version SET version_num = $1", old)
        finally:
            await conn.close()

    old_head = asyncio.run(corrupt())
    try:
        with pytest.raises(SchemaIncompatibleError):
            verify_schema(APP_DSN)
    finally:
        asyncio.run(restore(old_head))
    assert verify_schema(APP_DSN) == head


@pytest.mark.asyncio
async def test_runtime_app_minimal_permissions_and_append_only_audit() -> None:
    conn = await asyncpg.connect(APP_DSN)
    code = f"synthetic-{uuid.uuid4().hex[:8]}"
    login = f"synthetic-login-{uuid.uuid4().hex[:8]}"
    try:
        tenant_id = await conn.fetchval(
            "INSERT INTO tenants (id, code, display_name, status, created_at) "
            "VALUES (gen_random_uuid(), $1, 'Synthetic', 'ACTIVE', now()) RETURNING id",
            code,
        )
        assert await conn.fetchval("SELECT count(*) FROM tenants WHERE id = $1", tenant_id) == 1

        await conn.execute(
            "INSERT INTO login_throttle (login, failed_count, window_started) VALUES ($1, 1, now())", login
        )
        await conn.execute("UPDATE login_throttle SET failed_count = 2 WHERE login = $1", login)
        assert await conn.fetchval("SELECT failed_count FROM login_throttle WHERE login = $1", login) == 2
        await conn.execute("DELETE FROM login_throttle WHERE login = $1", login)

        await conn.execute(
            """
            INSERT INTO audit_events (
                id, tenant_id, event_type, actor_id, entity_type, entity_id,
                before_json, after_json, correlation_id, occurred_at, severity
            ) VALUES (
                gen_random_uuid(), $1, 'INGEST_REJECTED', NULL, 'synthetic', NULL,
                NULL, NULL, 'synthetic-corr', now() - interval '60 days', 'INFO'
            )
            """,
            tenant_id,
        )
        assert await conn.fetchval("SELECT public.factorix_prune_audit_noise(now(), 10)") == 1

        # Runtime insert/delete path on the pre-provisioned observation partition; UPDATE is denied.
        obs_id = await conn.fetchval(
            """
            INSERT INTO observations (
                id, tenant_id, resource_id, signal_id, event_uid, event_time, received_time,
                value_type, value_json, quality, origin, config_revision, provenance_json
            ) VALUES (
                gen_random_uuid(), $1, gen_random_uuid(), gen_random_uuid(), $2, now(), now(),
                'float', '{"v": 1}'::jsonb, 'GOOD', 'TEST', 1, '{}'::jsonb
            ) RETURNING id
            """,
            tenant_id,
            f"obs-{uuid.uuid4().hex[:8]}",
        )
        await conn.execute("DELETE FROM observations WHERE id = $1", obs_id)

        for sql in (
            "UPDATE audit_events SET severity = 'WARN'",
            "DELETE FROM audit_events",
            "UPDATE observations SET quality = 'BAD'",
            "CREATE TABLE public.fx_should_fail (id int)",
            "UPDATE alembic_version SET version_num = 'x'",
            "DELETE FROM alembic_version",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(sql)

        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE factorix_owner")

        privs = await conn.fetchrow(
            """
            SELECT
              has_table_privilege('factorix_app', 'public.observations', 'SELECT') AS obs_select,
              has_table_privilege('factorix_app', 'public.observations', 'INSERT') AS obs_insert,
              has_table_privilege('factorix_app', 'public.observations', 'UPDATE') AS obs_update,
              has_table_privilege('factorix_app', 'public.observations', 'DELETE') AS obs_delete,
              has_table_privilege('factorix_app', 'public.audit_events', 'UPDATE') AS audit_update,
              has_table_privilege('factorix_app', 'public.audit_events', 'DELETE') AS audit_delete,
              has_table_privilege('factorix_app', 'public.alembic_version', 'SELECT') AS alembic_select,
              pg_has_role('factorix_app', 'factorix_explorer_ro', 'USAGE') AS explorer_usage,
              pg_has_role('factorix_app', 'factorix_explorer_ro', 'SET') AS explorer_set,
              pg_has_role('factorix_app', 'factorix_owner', 'SET') AS owner_set
            """
        )
        assert privs["obs_select"] and privs["obs_insert"] and not privs["obs_update"] and privs["obs_delete"]
        assert not privs["audit_update"] and not privs["audit_delete"]
        assert privs["alembic_select"]
        assert not privs["explorer_usage"] and privs["explorer_set"]
        assert not privs["owner_set"]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_explorer_isolated_read_only_and_sensitive_denial() -> None:
    conn = await asyncpg.connect(APP_DSN)
    try:
        async with conn.transaction():
            await conn.execute("SET TRANSACTION READ ONLY")
            await conn.execute("SET LOCAL ROLE factorix_explorer_ro")
            assert await conn.fetchval("SELECT current_user") == "factorix_explorer_ro"
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.fetchval("SELECT count(*) FROM public.admin_accounts")
        # Application identity itself retains its direct SELECT on auth tables.
        assert await conn.fetchval("SELECT count(*) FROM public.admin_accounts") >= 0
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_role_attributes_ownership_and_explorer_membership_model() -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        roles = {
            row["rolname"]: row
            for row in await conn.fetch(
                "SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb "
                "FROM pg_roles WHERE rolname IN ('factorix_owner','factorix_migrator','factorix_app','factorix_explorer_ro')"
            )
        }
        assert roles["factorix_owner"]["rolcanlogin"] is False
        assert roles["factorix_migrator"]["rolcanlogin"] is True
        assert roles["factorix_app"]["rolcanlogin"] is True
        assert roles["factorix_explorer_ro"]["rolcanlogin"] is False
        for role in roles.values():
            assert not (role["rolsuper"] or role["rolcreaterole"] or role["rolcreatedb"]), role["rolname"]
        assert (
            await conn.fetchval(
                "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"
            )
            == "factorix_owner"
        )
        assert (
            await conn.fetchval(
                "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'public'"
            )
            == "factorix_owner"
        )
        fn_owner, secdef = await conn.fetchrow(
            "SELECT pg_get_userbyid(proowner), prosecdef FROM pg_proc "
            "WHERE proname = 'factorix_prune_audit_noise'"
        )
        assert fn_owner == "factorix_owner" and secdef is True
        membership = await conn.fetchrow(
            "SELECT pg_has_role('factorix_app','factorix_explorer_ro','SET') AS can_set, "
            "pg_has_role('factorix_app','factorix_explorer_ro','USAGE') AS inherits"
        )
        assert membership["can_set"] is True and membership["inherits"] is False
    finally:
        await conn.close()
