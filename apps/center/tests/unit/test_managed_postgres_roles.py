"""Managed PostgreSQL least-privilege provisioning helper and idempotent SQL contract."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[4]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from factorix_core.secret_files import SecretConflictError, SecretError  # noqa: E402
from infrastructure.docker import provision_managed_db as PM  # noqa: E402

SQL_PATH = REPO / "infrastructure" / "postgres" / "002_managed_roles.sql"
GRANTS_SQL_PATH = REPO / "infrastructure" / "postgres" / "003_managed_grants.sql"
APP_PW = "app-password-never-argv-0123456789"
MIG_PW = "migrator-password-never-argv-987654"


def _env(**extra: str) -> dict[str, str]:
    base = {
        "POSTGRES_USER": "factorix_admin",
        "POSTGRES_PASSWORD": "admin-password-never-argv-12345",
        "POSTGRES_DB": "factorix",
        "POSTGRES_APP_PASSWORD": APP_PW,
        "POSTGRES_MIGRATOR_PASSWORD": MIG_PW,
    }
    base.update(extra)
    return base


def test_role_sql_is_idempotent_and_least_privilege() -> None:
    sql = SQL_PATH.read_text(encoding="utf-8")
    assert "\\getenv app_password POSTGRES_APP_PASSWORD" in sql
    assert "\\getenv migrator_password POSTGRES_MIGRATOR_PASSWORD" in sql
    assert "WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname" in sql
    assert "ALTER ROLE %I WITH NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS" in sql
    assert "ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS" in sql
    assert 'GRANT :"owner_role" TO :"migrator_user"' in sql
    assert 'ALTER ROLE :"migrator_user" SET role = :\'owner_role\'' in sql
    assert 'ALTER DATABASE :"database" OWNER TO :"owner_role"' in sql
    assert 'ALTER SCHEMA public OWNER TO :"owner_role"' in sql
    assert 'REVOKE ALL ON SCHEMA public FROM PUBLIC' in sql
    assert 'REVOKE CREATE ON SCHEMA public FROM :"app_user"' in sql
    assert 'GRANT :"explorer_role" TO :"app_user", :"migrator_user" WITH INHERIT FALSE, SET TRUE' in sql
    assert "GRANT SELECT ON ALL TABLES IN SCHEMA public TO :\"app_user\"" in sql
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES" not in sql
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES" not in sql
    assert "GRANT ALL" not in sql
    assert "SUPERUSER" in sql and "NOSUPERUSER" in sql
    # Role provisioning never mutates application data/schema, keeping the clean-state contract intact.
    for mutation in ("CREATE TABLE", "DROP TABLE", "INSERT INTO", "TRUNCATE TABLE", "DELETE FROM"):
        assert mutation not in sql, mutation
    # Passwords are never passed via psql -v / argv.
    assert "-v" in " ".join(PM.psql_command())
    assert not any("PASSWORD" in part or APP_PW in part or MIG_PW in part for part in PM.psql_command())


def test_grants_sql_is_explicit_least_privilege_matrix() -> None:
    sql = GRANTS_SQL_PATH.read_text(encoding="utf-8")
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM :\"app_user\"" in sql
    assert "GRANT SELECT ON ALL TABLES IN SCHEMA public TO :\"app_user\"" in sql
    assert "GRANT INSERT ON TABLE" in sql and "GRANT UPDATE ON TABLE" in sql and "GRANT DELETE ON TABLE" in sql
    assert "GRANT ALL" not in sql
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES" not in sql
    # Append-only audit log: insert/select only; controlled fixed-type function handles noise prune.
    assert 'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE public.audit_events FROM :"app_user"' in sql
    assert 'GRANT SELECT, INSERT ON TABLE public.audit_events TO :"app_user"' in sql
    assert "CREATE OR REPLACE FUNCTION public.factorix_prune_audit_noise" in sql
    assert "SECURITY DEFINER" in sql and "SET search_path = pg_catalog, public" in sql
    assert "ALTER FUNCTION public.factorix_prune_audit_noise(timestamptz, integer) OWNER TO :\"owner_role\"" in sql
    assert "REVOKE ALL ON FUNCTION public.factorix_prune_audit_noise(timestamptz, integer) FROM PUBLIC" in sql
    for noise in ("INGEST_REJECTED", "CONNECTION_DEGRADED", "CONNECTION_RECOVERED", "EDGE_OFFLINE", "EDGE_ONLINE"):
        assert f"'{noise}'" in sql
    # Migration ledger is read-only to runtime on fresh provision too.
    assert 'REVOKE ALL ON TABLE public.alembic_version FROM :"app_user"' in sql
    assert 'GRANT SELECT ON TABLE public.alembic_version TO :"app_user"' in sql
    assert 'REVOKE UPDATE, TRUNCATE ON TABLE public.observations FROM :"app_user"' in sql
    assert "CREATE TABLE IF NOT EXISTS public.%I PARTITION OF public.observations" in sql

    # Tables that must not be in the UPDATE/INSERT/DELETE grant lists.
    def block(marker: str) -> str:
        start = sql.index(marker)
        return sql[start : sql.index("TO :\"app_user\";", start)]

    insert_block = block("-- INSERT grants")
    update_block = block("-- UPDATE grants")
    delete_block = block("-- DELETE grants")
    assert "public.audit_events" in insert_block and "public.audit_events" not in update_block
    assert "public.audit_events" not in delete_block
    assert "public.observations" in insert_block and "public.observations" not in update_block
    for append_only in (
        "public.replica_history_records",
        "public.replica_catalog_changes",
        "public.replication_gap_ranges",
        "public.storage_design_versions",
        "public.retention_jobs",
        "public.alembic_version",
    ):
        assert append_only not in update_block, append_only
        assert append_only not in delete_block, append_only
    # Required runtime mutations are present.
    for table in ("public.audit_events", "public.observations", "public.storage_operations", "public.connections"):
        assert table in insert_block, table
    for table in ("public.storage_operations", "public.connections", "public.storage_record_outbox"):
        assert table in update_block, table
    for table in ("public.observations", "public.storage_record_outbox", "public.saved_queries"):
        assert table in delete_block, table


def test_load_managed_roles_separates_admin_app_and_migrator(tmp_path: Path) -> None:
    roles = PM.load_managed_roles(_env())
    assert roles.owner_role == "factorix_owner"
    assert roles.app_user == "factorix_app" and roles.migrator_user == "factorix_migrator"
    assert roles.explorer_role == "factorix_explorer_ro"
    assert roles.admin_user == "factorix_admin"
    assert roles.app_password == APP_PW and roles.migrator_password == MIG_PW
    assert roles.admin_password != roles.app_password != roles.migrator_password
    assert roles.admin_host == "127.0.0.1"

    pw_file = tmp_path / "app.pw"
    pw_file.write_text(APP_PW + "\n", encoding="utf-8")
    env = _env(POSTGRES_APP_PASSWORD_FILE=str(pw_file))
    env.pop("POSTGRES_APP_PASSWORD")
    assert PM.load_managed_roles(env).app_password == APP_PW


def test_load_managed_roles_rejects_conflicts_missing_files_and_collisions(tmp_path: Path) -> None:
    pw_file = tmp_path / "other.pw"
    pw_file.write_text("different-password-value-0123456789\n", encoding="utf-8")
    with pytest.raises(SecretConflictError) as exc:
        PM.load_managed_roles(_env(POSTGRES_APP_PASSWORD_FILE=str(pw_file)))
    assert APP_PW not in str(exc.value)
    with pytest.raises(SecretError):
        PM.load_managed_roles({**_env(), "POSTGRES_APP_PASSWORD_FILE": str(tmp_path / "missing")})
    no_app = _env()
    no_app.pop("POSTGRES_APP_PASSWORD")
    with pytest.raises(SecretError):
        PM.load_managed_roles(no_app)
    with pytest.raises(SecretError, match="distinct"):
        PM.load_managed_roles(_env(POSTGRES_APP_USER="factorix_admin"))
    with pytest.raises(SecretError, match="distinct"):
        PM.load_managed_roles(_env(POSTGRES_APP_USER="factorix_migrator"))


def test_run_managed_provisioning_keeps_secrets_out_of_argv_and_logs() -> None:
    captured: dict[str, Any] = {}

    def fake_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["argv"] = argv
        captured.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    PM.run_managed_provisioning(_env(), runner=fake_runner)
    argv = captured["argv"]
    assert argv == ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-f", "-"]
    for value in (APP_PW, MIG_PW, _env()["POSTGRES_PASSWORD"]):
        assert value not in " ".join(argv)
    assert captured["input"] == SQL_PATH.read_text(encoding="utf-8")
    sub_env = captured["env"]
    assert sub_env["PGPASSWORD"] == _env()["POSTGRES_PASSWORD"]
    assert sub_env["POSTGRES_APP_PASSWORD"] == APP_PW
    assert sub_env["POSTGRES_MIGRATOR_PASSWORD"] == MIG_PW
    assert sub_env["POSTGRES_OWNER_ROLE"] == "factorix_owner"
    assert sub_env["POSTGRES_APP_USER"] == "factorix_app"
    assert sub_env["POSTGRES_MIGRATOR_USER"] == "factorix_migrator"


def test_run_managed_provisioning_failure_withholds_output_and_secrets() -> None:
    def failing_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, f"stdout {APP_PW}", f"stderr {MIG_PW}")

    with pytest.raises(PM.ProvisioningError) as exc:
        PM.run_managed_provisioning(_env(), runner=failing_runner)
    message = str(exc.value)
    assert "exit code 1" in message
    assert APP_PW not in message and MIG_PW not in message

def test_apply_managed_grants_uses_migrator_env_without_argv_secrets() -> None:
    captured: dict[str, Any] = {}

    def fake_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["argv"] = argv
        captured.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    env = {
        "FACTORIX_MIGRATION_DATABASE_URL": "postgresql+asyncpg://factorix_migrator:mig-pw-123@postgres:5432/factorix",
        "FACTORIX_DATABASE_URL": "postgresql+asyncpg://factorix_app:app-pw-123@postgres:5432/factorix",
    }
    PM.run_managed_grants(env, runner=fake_runner)
    assert captured["argv"] == ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-f", "-"]
    assert captured["input"] == GRANTS_SQL_PATH.read_text(encoding="utf-8")
    assert "mig-pw-123" not in " ".join(captured["argv"])
    assert captured["env"]["PGUSER"] == "factorix_migrator"
    assert captured["env"]["PGPASSWORD"] == "mig-pw-123"
    assert captured["env"]["POSTGRES_OWNER_ROLE"] == "factorix_owner"
    assert captured["env"]["POSTGRES_APP_USER"] == "factorix_app"
    assert "POSTGRES_APP_PASSWORD" not in captured["env"]


def test_apply_managed_grants_refuses_runtime_login_and_missing_url() -> None:
    with pytest.raises(SecretError):
        PM.run_managed_grants({"FACTORIX_DATABASE_URL": "postgresql+asyncpg://factorix_app:pw@postgres:5432/factorix"})
    with pytest.raises(SecretError, match="runtime login"):
        PM.run_managed_grants(
            {
                "FACTORIX_DATABASE_URL": "postgresql+asyncpg://factorix_app:pw@postgres:5432/factorix",
                "FACTORIX_MIGRATION_DATABASE_URL": "postgresql+asyncpg://factorix_app:other@postgres:5432/factorix",
            }
        )


def _migration_env(**extra: str) -> dict[str, str]:
    env = {
        "FACTORIX_SECURITY_PROFILE": "managed",
        "FACTORIX_SCHEMA_MODE": "migrate-only",
        "FACTORIX_MIGRATION_DATABASE_URL": f"postgresql+asyncpg://factorix_migrator:{MIG_PW}@postgres:5432/factorix",
        "POSTGRES_HOST": "postgres",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "factorix",
    }
    env.update(extra)
    return env


def test_managed_migration_runs_alembic_then_grants_without_runtime_secret() -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "sensitive stdout", "sensitive stderr")

    env = _migration_env()
    PM.run_managed_migration(env, runner=runner)
    assert len(calls) == 2
    assert calls[0][0] == ["alembic", "upgrade", "head"]
    assert Path(calls[0][1]["cwd"]) == Path("/opt/factorix/apps/center")
    assert calls[0][1]["env"] == env
    assert calls[0][1]["stdout"] is subprocess.DEVNULL and calls[0][1]["stderr"] is subprocess.DEVNULL
    assert "FACTORIX_DATABASE_URL" not in calls[0][1]["env"]
    assert calls[1][0] == ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-f", "-"]
    assert calls[1][1]["env"]["PGUSER"] == "factorix_migrator"
    assert calls[1][1]["env"]["PGPASSWORD"] == MIG_PW
    assert "POSTGRES_APP_PASSWORD" not in calls[1][1]["env"]
    assert "FACTORIX_DATABASE_URL" not in calls[1][1]["env"]
    assert MIG_PW not in " ".join(calls[0][0] + calls[1][0])


@pytest.mark.parametrize(
    "overrides",
    [
        {"FACTORIX_SECURITY_PROFILE": "legacy"},
        {"FACTORIX_SCHEMA_MODE": "verify"},
        {"FACTORIX_SCHEMA_MODE": "migrate"},
        {"POSTGRES_HOST": "other-db"},
        {"POSTGRES_PORT": "5433"},
        {"POSTGRES_DB": "otherdb"},
        {"FACTORIX_MIGRATION_DATABASE_URL": f"postgresql+asyncpg://factorix_migrator:{MIG_PW}@postgres:5432/factorix?host=evil"},
        {"FACTORIX_MIGRATION_DATABASE_URL": f"postgresql+asyncpg://factorix_migrator:{MIG_PW}@postgres:5432/factorix#x"},
        {"FACTORIX_MIGRATION_DATABASE_URL": f"postgresql+asyncpg://factorix_app:{APP_PW}@postgres:5432/factorix"},
        {"FACTORIX_MIGRATION_DATABASE_URL": f"postgresql://factorix_migrator:{MIG_PW}@postgres:5432/factorix"},
        {"POSTGRES_PORT": "not-a-port"},
        {"FACTORIX_DATABASE_URL": f"postgresql+asyncpg://factorix_app:{APP_PW}@postgres:5432/factorix"},
        {"FACTORIX_DATABASE_URL_FILE": "/run/secrets/database-url"},
        {"FACTORIX_MIGRATION_DATABASE_URL_FILE": "/run/secrets/migration-url"},
    ],
)
def test_managed_migration_refuses_wrong_mode_target_or_identity(overrides: dict[str, str]) -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    with pytest.raises(PM.ProvisioningError) as exc:
        PM.run_managed_migration(_migration_env(**overrides), runner=runner)
    assert calls == []
    assert MIG_PW not in str(exc.value) and APP_PW not in str(exc.value)


def test_managed_migration_stops_on_alembic_failure_without_leaking_output() -> None:
    calls: list[list[str]] = []

    def failing_runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 7, f"out {MIG_PW}", f"err {APP_PW}")

    with pytest.raises(PM.ProvisioningError) as exc:
        PM.run_managed_migration(_migration_env(), runner=failing_runner)
    assert len(calls) == 1 and calls[0] == ["alembic", "upgrade", "head"]
    message = str(exc.value)
    assert "exit code 7" in message
    assert MIG_PW not in message and APP_PW not in message
    assert PM.main(["migrate-managed", "extra"]) == 2
