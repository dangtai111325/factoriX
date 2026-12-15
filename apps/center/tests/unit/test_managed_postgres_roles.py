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


def test_sql_is_idempotent_and_least_privilege() -> None:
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
    assert 'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_user"' in sql
    assert 'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user"' in sql
    assert 'ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_role"' in sql
    assert 'GRANT :"explorer_role" TO :"app_user", :"migrator_user"' in sql
    assert "GRANT ALL" not in sql
    assert "SUPERUSER" in sql and "NOSUPERUSER" in sql
    # Role provisioning never mutates application data/schema, keeping the clean-state contract intact.
    for mutation in ("CREATE TABLE", "DROP TABLE", "INSERT INTO", "TRUNCATE TABLE", "DELETE FROM"):
        assert mutation not in sql, mutation
    # Passwords are never passed via psql -v / argv.
    assert "-v" in " ".join(PM.psql_command())
    assert not any("PASSWORD" in part or APP_PW in part or MIG_PW in part for part in PM.psql_command())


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