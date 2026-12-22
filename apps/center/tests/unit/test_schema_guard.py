"""Startup schema guard, managed migration credential policy and entrypoint contract."""

from __future__ import annotations

import asyncio
import io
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


def test_managed_verify_accepts_only_shipped_head_and_rejects_legacy_heads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SG, "expected_schema_heads", lambda *_a, **_k: ("0027_rbac_roles",))
    env = {"FACTORIX_SECURITY_PROFILE": "managed", "FACTORIX_SCHEMA_MODE": "verify"}
    dsn = "postgresql+asyncpg://app:pw@postgres:5432/factorix"
    monkeypatch.setattr(SG, "database_schema_heads", lambda _dsn: ("0027_rbac_roles",))
    assert SG.verify_schema(dsn=dsn, environ=env) == "0027_rbac_roles"
    for head in ("0026_archive_retention", "0025_protocol_driver_framework"):
        monkeypatch.setattr(SG, "database_schema_heads", lambda _dsn, h=head: (h,))
        with pytest.raises(SG.SchemaIncompatibleError, match="incompatible"):
            SG.verify_schema(dsn=dsn, environ=env)


def test_legacy_compat_cannot_be_used_under_managed_even_if_env_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SG, "expected_schema_heads", lambda *_a, **_k: ("0027_rbac_roles",))
    called: list[str] = []
    monkeypatch.setattr(
        SG,
        "database_schema_heads",
        lambda dsn: (called.append(dsn) or ("0027_rbac_roles",)),
    )
    env = {
        "FACTORIX_SECURITY_PROFILE": "managed",
        "FACTORIX_SCHEMA_MODE": "verify",
        "FACTORIX_LEGACY_SCHEMA_HEAD": "0026_archive_retention",
    }
    with pytest.raises(SG.SchemaGuardError, match="legacy"):
        SG.resolve_startup_plan(env)
    with pytest.raises(SG.SchemaGuardError, match="legacy"):
        SG.verify_schema(dsn="postgresql+asyncpg://app:pw@postgres:5432/factorix", environ=env)
    assert called == []


def test_legacy_verify_accepts_explicit_approved_0026_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SG, "expected_schema_heads", lambda *_a, **_k: ("0027_rbac_roles",))
    dsn = "postgresql+asyncpg://app:pw@postgres:5432/factorix"
    compat = {
        "FACTORIX_SECURITY_PROFILE": "legacy",
        "FACTORIX_SCHEMA_MODE": "verify",
        "FACTORIX_LEGACY_SCHEMA_HEAD": "0026_archive_retention",
    }
    monkeypatch.setattr(SG, "database_schema_heads", lambda _dsn: ("0026_archive_retention",))
    assert SG.verify_schema(dsn=dsn, environ=compat) == "0026_archive_retention"
    monkeypatch.setattr(SG, "database_schema_heads", lambda _dsn: ("0027_rbac_roles",))
    with pytest.raises(SG.SchemaIncompatibleError, match="incompatible"):
        SG.verify_schema(dsn=dsn, environ=compat)
    for head in (
        ("0025_protocol_driver_framework",),
        ("0026_archive_retention", "0027_rbac_roles"),
        (),
    ):
        monkeypatch.setattr(SG, "database_schema_heads", lambda _dsn, h=head: h)
        with pytest.raises(SG.SchemaIncompatibleError, match="incompatible"):
            SG.verify_schema(dsn=dsn, environ=compat)
    # Explicit compatibility does not widen ordinary verify, including the explicit legacy mode.
    plain = {"FACTORIX_SECURITY_PROFILE": "legacy", "FACTORIX_SCHEMA_MODE": "verify"}
    with pytest.raises(SG.SchemaIncompatibleError, match="incompatible"):
        SG.verify_schema(dsn=dsn, environ=plain)


def test_legacy_verify_rejects_unknown_compat_or_missing_compat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SG, "expected_schema_heads", lambda *_a, **_k: ("0027_rbac_roles",))
    dsn = "postgresql+asyncpg://app:pw@postgres:5432/factorix"
    monkeypatch.setattr(SG, "database_schema_heads", lambda _dsn: ("0026_archive_retention",))
    legacy_verify = {"FACTORIX_SECURITY_PROFILE": "legacy", "FACTORIX_SCHEMA_MODE": "verify"}
    with pytest.raises(SG.SchemaIncompatibleError, match="FACTORIX_LEGACY_SCHEMA_HEAD"):
        SG.verify_schema(dsn=dsn, environ=legacy_verify)
    for bad in (
        "0025_protocol_driver_framework",
        "0026_archive_retention,0025_protocol_driver_framework",
        "0027_rbac_roles",
        " 0026_archive_retention ",
    ):
        with pytest.raises(SG.SchemaGuardError, match="FACTORIX_LEGACY_SCHEMA_HEAD"):
            SG.verify_schema(
                dsn=dsn,
                environ={**legacy_verify, "FACTORIX_LEGACY_SCHEMA_HEAD": bad},
            )
    # The compatibility pin accepts only its declared revision, never the shipped head.
    assert SG.accepted_schema_heads(("0027_rbac_roles",), {
        "FACTORIX_SECURITY_PROFILE": "legacy",
        "FACTORIX_SCHEMA_MODE": "verify",
        "FACTORIX_LEGACY_SCHEMA_HEAD": "0026_archive_retention",
    }) == ("0026_archive_retention",)
    # Compatibility is valid only on an explicit legacy verify, never on mutating legacy startup.
    for mode in ("", "migrate", "migrate-only"):
        with pytest.raises(SG.SchemaGuardError, match="legacy"):
            SG.verify_schema(
                dsn=dsn,
                environ={
                    "FACTORIX_SECURITY_PROFILE": "legacy",
                    "FACTORIX_SCHEMA_MODE": mode,
                    "FACTORIX_LEGACY_SCHEMA_HEAD": "0026_archive_retention",
                },
            )


def test_entrypoint_rejects_managed_legacy_head_before_side_effects() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    guard = text.index('LEGACY_SCHEMA_HEAD="${FACTORIX_LEGACY_SCHEMA_HEAD:-}"')
    assert guard < text.index("resolve_database_url()")
    rejection = (
        "FACTORIX_LEGACY_SCHEMA_HEAD is allowed only with "
        "FACTORIX_SECURITY_PROFILE=legacy and FACTORIX_SCHEMA_MODE=verify"
    )
    assert rejection in text
    assert "Unsupported FACTORIX_LEGACY_SCHEMA_HEAD" in text
    assert "0026_archive_retention)" in text
    for side_effect in (
        'mkdir -p "$PGDATA"',
        "initdb",
        "pg_ctl",
        "bootstrap_db.py",
        "schema_guard validate-migration",
    ):
        assert guard < text.index(side_effect), side_effect


@pytest.mark.parametrize("payload", [b"", b"x" * 4097, b"bad\ninput", b"\x00", b"\xff"])
def test_isolated_verify_rejects_bad_input(monkeypatch: pytest.MonkeyPatch, payload: bytes) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    monkeypatch.setenv("FACTORIX_SCHEMA_MODE", "verify")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload)))
    monkeypatch.setattr(SG, "verify_schema", lambda **kw: pytest.fail("unexpected database call"))
    assert SG.main(["verify-stdin"]) == 2


def test_isolated_verify_uses_only_runtime_input(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    monkeypatch.setenv("FACTORIX_SCHEMA_MODE", "verify")
    monkeypatch.setenv("FACTORIX_DATABASE_URL", "wrong")
    url = "postgresql://app:canary@postgres/db"
    calls: list[str] = []

    def verify(*, dsn: str) -> str:
        calls.append(dsn)
        return "head"

    monkeypatch.setattr(SG, "verify_schema", verify)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(url.encode())))
    assert SG.main(["verify-stdin"]) == 0
    assert calls == [url]
    assert "canary" not in str(capsys.readouterr())
