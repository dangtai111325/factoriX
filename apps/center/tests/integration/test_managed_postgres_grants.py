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
from urllib.parse import unquote, urlparse

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factorix.modules.identity import UserPatchIn, principal_from_token, update_admin_user
from factorix.platform.errors import AppError
from factorix.platform.schema_guard import SchemaIncompatibleError, expected_schema_heads, verify_schema

_ACTIVATED = os.environ.get("FACTORIX_MANAGED_TEST_DB") == "1"
pytestmark = pytest.mark.skipif(
    not _ACTIVATED,
    reason="managed PostgreSQL integration requires explicit disposable database URLs",
)

APP_DSN = os.environ.get("FACTORIX_MANAGED_TEST_APP_URL", "")
MIGRATION_DSN = os.environ.get("FACTORIX_MANAGED_TEST_MIGRATION_URL", "")
ADMIN_DSN = os.environ.get("FACTORIX_MANAGED_TEST_ADMIN_URL", "")
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "postgres-test", "factorix-pg-test"}
_ALLOWED_DBS = {"factorix_test", "factorix_ci", "test_db"}


def _assert_disposable_targets() -> None:
    """Fail closed before mutation: every explicit DSN must target the guarded disposable test DB."""
    if os.environ.get("FACTORIX_ENABLE_DESTRUCTIVE_TESTS") != "YES_I_USE_EPHEMERAL_DB":
        raise RuntimeError("Managed integration guard missing for explicit disposable database.")
    app = urlparse(os.environ.get("FACTORIX_DATABASE_URL", ""))
    if app.scheme != "postgresql+asyncpg" or app.query or app.fragment:
        raise RuntimeError("Managed integration guard requires a plain app SQLAlchemy PostgreSQL URL.")
    if not app.username or not app.password:
        raise RuntimeError("Managed integration guard requires primary app credentials.")
    host = (app.hostname or "").lower()
    database = unquote(app.path.lstrip("/")).lower()
    port = app.port or 5432
    if host not in _ALLOWED_HOSTS or (database not in _ALLOWED_DBS and not database.endswith(("_test", "-test"))):
        raise RuntimeError("Managed integration guard refused: primary target is not an authorized test database.")
    for name, dsn in (
        ("APP", APP_DSN),
        ("MIGRATION", MIGRATION_DSN),
        ("ADMIN", ADMIN_DSN),
    ):
        parsed = urlparse(dsn)
        if parsed.scheme not in {"postgresql", "postgres"} or parsed.query or parsed.fragment:
            raise RuntimeError(f"Managed integration {name} DSN must use plain postgresql:// without query overrides.")
        if (
            (parsed.hostname or "").lower() != host
            or unquote(parsed.path.lstrip("/")).lower() != database
            or (parsed.port or 5432) != port
        ):
            raise RuntimeError(f"Managed integration {name} DSN must match the guarded test target.")
        if not parsed.username or not parsed.password:
            raise RuntimeError(f"Managed integration {name} DSN must include synthetic credentials.")


if _ACTIVATED:
    _assert_disposable_targets()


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
        tenant_update = await conn.fetchrow(
            "SELECT has_table_privilege('factorix_app', 'public.tenants', 'UPDATE') AS table_update, "
            "has_column_privilege('factorix_app', 'public.tenants', 'id', 'UPDATE') AS id_update"
        )
        assert not tenant_update["table_update"] and not tenant_update["id_update"]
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


@pytest.mark.asyncio
async def test_two_real_sessions_serialize_last_admin_and_revoke_sessions() -> None:
    """Two independent sessions contend for the tenant advisory lock; only one can leave a sole admin."""
    from factorix.platform.security import hash_token

    suffix = uuid.uuid4().hex[:10]
    tenant_id = uuid.uuid4()
    admin_a = uuid.uuid4()
    admin_b = uuid.uuid4()
    token_a = f"tok-a-{suffix}"
    token_b = f"tok-b-{suffix}"
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"], pool_size=4, max_overflow=2)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as setup:
            await setup.begin()
            await setup.execute(
                text(
                    "INSERT INTO tenants (id, code, display_name, status, created_at) "
                    "VALUES (:id, :code, 'Synthetic RBAC', 'ACTIVE', now())"
                ),
                {"id": tenant_id, "code": f"rbac-{suffix}"},
            )
            for admin_id, label in ((admin_a, "admina"), (admin_b, "adminb")):
                await setup.execute(
                    text(
                        "INSERT INTO admin_accounts "
                        "(id, tenant_id, login, email, password_hash, locale, timezone, full_name, role, created_at) "
                        "VALUES (:id, :tenant_id, :login, :email, 'synthetic-unused-hash', 'en', 'UTC', :name, "
                        "'ADMINISTRATOR', now())"
                    ),
                    {
                        "id": admin_id,
                        "tenant_id": tenant_id,
                        "login": f"{label}{suffix}",
                        "email": f"{label}{suffix}@example.com",
                        "name": label,
                    },
                )
            for admin_id, token, csrf in ((admin_a, token_a, "csrf-a"), (admin_b, token_b, "csrf-b")):
                await setup.execute(
                    text(
                        "INSERT INTO sessions (id, admin_id, token_hash, csrf_hash, expires_at, created_at) "
                        "VALUES (:id, :admin_id, :token, :csrf, now() + interval '1 hour', now())"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "admin_id": admin_id,
                        "token": hash_token(token),
                        "csrf": hash_token(csrf),
                    },
                )
            await setup.commit()

        async with factory() as session:
            principal = await principal_from_token(session, token_b)
            assert principal["role"] == "ADMINISTRATOR" and principal["admin_id"] == admin_b

        async with factory() as session_a:
            await session_a.begin()
            pid_a = (await session_a.execute(text("SELECT pg_backend_pid()"))).scalar_one()
            # A demotes A; tenant lock + role update are not committed yet.
            await update_admin_user(
                session_a,
                tenant_id=tenant_id,
                actor_id=admin_b,
                user_id=admin_a,
                body=UserPatchIn(role="VIEWER"),
                correlation_id=f"demote-a-{suffix}",
            )

            async def competing_update() -> None:
                async with factory() as session_b:
                    await session_b.begin()
                    try:
                        await update_admin_user(
                            session_b,
                            tenant_id=tenant_id,
                            actor_id=admin_a,
                            user_id=admin_b,
                            body=UserPatchIn(role="VIEWER"),
                            correlation_id=f"demote-b-{suffix}",
                        )
                        await session_b.commit()
                    except AppError:
                        await session_b.rollback()
                        raise

            task_b = asyncio.create_task(competing_update())
            try:
                admin_conn = await asyncpg.connect(ADMIN_DSN)
                try:
                    observed_blocker: list[int] = []
                    for _ in range(60):
                        waiters = await admin_conn.fetch(
                            "SELECT pid, pg_blocking_pids(pid) AS blockers FROM pg_stat_activity "
                            "WHERE datname = current_database() AND usename = 'factorix_app' "
                            "AND wait_event_type = 'Lock' AND pid <> $1",
                            pid_a,
                        )
                        for waiter in waiters:
                            if pid_a in waiter["blockers"]:
                                observed_blocker = list(waiter["blockers"])
                                break
                        if observed_blocker:
                            break
                        await asyncio.sleep(0.05)
                    assert observed_blocker and not task_b.done()
                finally:
                    await admin_conn.close()
                await session_a.commit()
                with pytest.raises(AppError) as conflict:
                    await asyncio.wait_for(task_b, timeout=5)
                assert conflict.value.status == 409 and conflict.value.code == "LAST_ADMIN"
            finally:
                if not task_b.done():
                    task_b.cancel()
                await asyncio.gather(task_b, return_exceptions=True)
                if session_a.in_transaction():
                    await session_a.rollback()

        async with factory() as check_session:
            active_admins = (
                await check_session.execute(
                    text(
                        "SELECT count(*) FROM admin_accounts WHERE tenant_id = :tenant_id "
                        "AND disabled_at IS NULL AND role = 'ADMINISTRATOR'"
                    ),
                    {"tenant_id": tenant_id},
                )
            ).scalar_one()
            assert active_admins == 1
            with pytest.raises(AppError) as revoked:
                await principal_from_token(check_session, token_a)
            assert revoked.value.status == 401
            still_admin = await principal_from_token(check_session, token_b)
            assert still_admin["role"] == "ADMINISTRATOR" and still_admin["admin_id"] == admin_b
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_application_credentials_are_revocable_but_not_replaceable() -> None:
    _assert_disposable_targets()
    conn = await asyncpg.connect(APP_DSN)
    try:
        for table in ("integration_applications", "integration_credentials"):
            for privilege in ("SELECT", "INSERT"):
                assert await conn.fetchval("SELECT has_table_privilege($1, $2)", table, privilege)
            for privilege in ("DELETE", "TRUNCATE", "UPDATE"):
                assert not await conn.fetchval("SELECT has_table_privilege($1, $2)", table, privilege)
        for column in ("revoked_at", "last_used_at", "verifier", "expires_at", "application_id"):
            allowed = await conn.fetchval(
                "SELECT has_column_privilege('integration_credentials', $1, 'UPDATE')", column,
            )
            assert allowed == (column in {"revoked_at", "last_used_at"})
        for table in ("edge_external_export_grants", "replica_external_export_grants"):
            for privilege in ("SELECT", "INSERT", "DELETE", "UPDATE", "TRUNCATE"):
                allowed = await conn.fetchval("SELECT has_table_privilege($1, $2)", table, privilege)
                assert allowed == (privilege in {"SELECT", "INSERT", "DELETE"})
    finally:
        await conn.close()
