"""Startup schema guard, managed migration credential policy and entrypoint contract."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from factorix.platform import schema_guard as SG

REPO = Path(__file__).resolve().parents[4]
ENTRYPOINT = REPO / "infrastructure" / "docker" / "entrypoint.sh"


def test_single_expected_head_from_shipped_migration_graph() -> None:
    heads = SG.expected_schema_heads()
    assert len(heads) == 1
    assert heads[0].startswith("0")


def test_resolve_startup_plan_profile_modes() -> None:
    assert SG.resolve_startup_plan({}) == ("legacy", "migrate")
    assert SG.resolve_startup_plan({"FACTORIX_SECURITY_PROFILE": "legacy", "FACTORIX_SCHEMA_MODE": "verify"}) == (
        "legacy",
        "verify",
    )
    assert SG.resolve_startup_plan({"FACTORIX_SECURITY_PROFILE": "managed"}) == ("managed", "verify")
    assert SG.resolve_startup_plan(
        {"FACTORIX_SECURITY_PROFILE": "managed", "FACTORIX_SCHEMA_MODE": "verify-only"}
    ) == ("managed", "verify")
    assert SG.resolve_startup_plan(
        {"FACTORIX_SECURITY_PROFILE": "managed", "FACTORIX_SCHEMA_MODE": "migrate-only"}
    ) == ("managed", "migrate-only")
    with pytest.raises(SG.SchemaGuardError, match="managed"):
        SG.resolve_startup_plan({"FACTORIX_SECURITY_PROFILE": "managed", "FACTORIX_SCHEMA_MODE": "migrate"})
    with pytest.raises(SG.SchemaGuardError):
        SG.resolve_startup_plan({"FACTORIX_SECURITY_PROFILE": "other"})
    with pytest.raises(SG.SchemaGuardError):
        SG.resolve_startup_plan({"FACTORIX_SCHEMA_MODE": "bogus"})


def test_managed_one_shot_requires_distinct_migrator_credentials() -> None:
    base = {
        "FACTORIX_SECURITY_PROFILE": "managed",
        "FACTORIX_SCHEMA_MODE": "migrate-only",
        "FACTORIX_DATABASE_URL": "postgresql+asyncpg://factorix_app:app-pw@postgres:5432/factorix",
    }
    with pytest.raises(SG.SchemaGuardError, match="FACTORIX_MIGRATION_DATABASE_URL"):
        SG.validate_migration_configuration(base)
    same_login = {
        **base,
        "FACTORIX_MIGRATION_DATABASE_URL": "postgresql+asyncpg://factorix_app:other-pw@postgres:5432/factorix",
    }
    with pytest.raises(SG.SchemaGuardError, match="distinct"):
        SG.validate_migration_configuration(same_login)
    ok = {
        **base,
        "FACTORIX_MIGRATION_DATABASE_URL": "postgresql+asyncpg://factorix_migrator:mig-pw@postgres:5432/factorix",
    }
    assert SG.validate_migration_configuration(ok) == "migrate-only"


def test_verify_schema_checks_head_with_read_only_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class _Txn:
        async def __aenter__(self) -> "_Txn":
            return self

        async def __aexit__(self, *_args: Any) -> bool:
            return False

    class _Conn:
        def transaction(self, *, readonly: bool = False) -> _Txn:
            seen["readonly"] = readonly
            return _Txn()

        async def fetch(self, sql: str, *_args: Any) -> list[dict[str, str]]:
            seen["sql"] = sql
            return [{"version_num": "0026_archive_retention"}]

        async def close(self) -> None:
            seen["closed"] = True

    conn = _Conn()

    async def fake_connect(dsn: str, **_kw: Any) -> _Conn:
        seen["dsn"] = dsn
        return conn

    monkeypatch.setattr(SG.asyncpg, "connect", fake_connect)
    monkeypatch.setattr(SG, "expected_schema_heads", lambda *_a, **_k: ("0026_archive_retention",))
    head = SG.verify_schema(dsn="postgresql+asyncpg://app:pw@postgres:5432/factorix")
    assert head == "0026_archive_retention"
    assert seen["readonly"] is True
    assert seen["sql"].strip().upper().startswith("SELECT")
    assert "alembic_version" in seen["sql"]
    assert seen["dsn"] == "postgresql://app:pw@postgres:5432/factorix"
    assert seen["closed"] is True


def test_verify_schema_refuses_incompatible_head(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SG, "expected_schema_heads", lambda *_a, **_k: ("0026_archive_retention",))
    monkeypatch.setattr(SG, "database_schema_heads", lambda _dsn: ("0025_protocol_driver_framework",))
    with pytest.raises(SG.SchemaIncompatibleError, match="incompatible"):
        SG.verify_schema(dsn="postgresql+asyncpg://app:pw@postgres:5432/factorix")


def test_verify_schema_uses_file_dsn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "db_url"
    url = "postgresql+asyncpg://app:pw@postgres:5432/factorix"
    path.write_text(url + "\n", encoding="utf-8")
    captured: list[str] = []
    monkeypatch.setattr(SG, "expected_schema_heads", lambda *_a, **_k: ("0026_archive_retention",))
    monkeypatch.setattr(SG, "database_schema_heads", lambda dsn: (captured.append(dsn) or ("0026_archive_retention",)))
    env = {"FACTORIX_DATABASE_URL_FILE": str(path)}
    assert SG.verify_schema(environ=env) == "0026_archive_retention"
    assert captured == [url]


def test_entrypoint_contract_has_verify_only_and_refuses_managed_migrate() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "validate_secret_inputs()" in text
    assert "python -m factorix.platform.schema_guard verify" in text
    assert "FACTORIX_SECURITY_PROFILE:-legacy" in text
    assert "SCHEMA_MODE=\"verify\"" in text
    assert "SCHEMA_MODE=\"migrate\"" in text
    assert "  migrate)\n    alembic upgrade head" in text
    assert "Refusing schema-mutating migrate mode" in text
    assert "migrate-only|migrate_only)" in text
    assert "python -m factorix.platform.schema_guard validate-migration" in text
    assert "exit 0" in text
    # The verify branch must never run alembic upgrade.
    verify_start = text.index("verify|verify-only|verify_only)")
    verify_branch = text[verify_start : text.index(";;", verify_start)]
    assert "alembic upgrade head" not in verify_branch
    assert "resolve_database_url" in text
    assert "FACTORIX_DATABASE_URL\", \"\"" not in text  # no direct raw env read left in Python helpers

def test_entrypoint_validates_profile_and_mode_before_any_db_side_effect() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    profile_idx = text.index('SECURITY_PROFILE="${FACTORIX_SECURITY_PROFILE:-legacy}"')
    schema_idx = text.index('SCHEMA_MODE="${FACTORIX_SCHEMA_MODE:-}"')
    for side_effect in ('mkdir -p "$PGDATA"', "initdb", "pg_ctl", "bootstrap_db.py"):
        assert profile_idx < text.index(side_effect), side_effect
        assert schema_idx < text.index(side_effect), side_effect
    assert "Managed security profile requires an external PostgreSQL URL (missing or loopback host)" in text
    assert "Schema verify mode requires a reachable PostgreSQL database; refusing to initialize embedded PostgreSQL." in text
    assert text.index("Schema verify mode requires a reachable PostgreSQL database") < text.index("initdb")
    assert "Refusing embedded PostgreSQL startup for this profile/mode." in text
    assert "FACTORIX_VERIFY_DB_WAIT_ATTEMPTS" in text

    migrate_only = text.index("migrate-only)")
    block = text[migrate_only : text.index(";;", migrate_only)]
    assert "alembic upgrade head" in block and "provision_managed_db.py apply-grants" in block
    assert block.index("alembic upgrade head") < block.index("apply-grants")
    assert "exit 0" in block


def test_runtime_entrypoint_never_runs_migrations_in_managed_verify_mode() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    verify_start = text.index("verify)")
    verify_block = text[verify_start : text.index(";;", verify_start)]
    assert "schema_guard verify" in verify_block
    assert "alembic upgrade head" not in verify_block
    assert "bootstrap_db.py" not in verify_block
    assert "initdb" not in verify_block
