"""Managed install lifecycle contract: provision -> migrate -> verify -> app runtime, without secrets in app."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIFECYCLE = ROOT / "apps" / "bootstrap" / "src" / "lifecycle" / "mod.rs"
COMPOSE = ROOT / "infrastructure" / "distribution" / "compose.template.yaml"


def _fn_body(source: str, name: str) -> str:
    start = source.index(f"fn {name}(")
    next_fn = source.find("\nfn ", start + 1)
    return source[start:] if next_fn == -1 else source[start:next_fn]


def test_lifecycle_runs_provision_migrate_verify_before_app_in_order() -> None:
    source = LIFECYCLE.read_text(encoding="utf-8")
    body = _fn_body(source, "start_core")
    stages = [
        body.index('j.stage(root, "StartingDatabases")?'),
        body.index('j.stage(root, "ProvisioningDatabase")?'),
        body.index('j.stage(root, "MigratingDatabase")?'),
        body.index('j.stage(root, "VerifyingDatabaseRuntime")?'),
        body.index('j.stage(root, "StartingApplication")?'),
    ]
    assert stages == sorted(stages)
    assert body.index("provision_managed_database(d, root, &i.plan.project)?;") < body.index(
        "migrate_managed_database(d, root, &i.plan.project)?;"
    )
    assert body.index("migrate_managed_database(d, root, &i.plan.project)?;") < body.index(
        "verify_managed_runtime(d, root, &i.plan.project)?;"
    )
    assert body.index("verify_managed_runtime(d, root, &i.plan.project)?;") < body.index(
        'j.stage(root, "StartingApplication")?'
    )
    # Failures propagate through journaled stages (no swallowed maintenance errors).
    for call in (
        "provision_managed_database(d, root, &i.plan.project)?",
        "migrate_managed_database(d, root, &i.plan.project)?",
        "verify_managed_runtime(d, root, &i.plan.project)?",
    ):
        assert call in body


def test_lifecycle_one_shots_use_protected_env_file_and_are_transient() -> None:
    source = LIFECYCLE.read_text(encoding="utf-8")
    helper = _fn_body(source, "compose_run_one_shot")
    for token in ('"run"', '"--rm"', '"--no-deps"', '"--pull"', '"never"', '"--env-from-file"'):
        assert token in helper, token
    provision = _fn_body(source, "provision_managed_database")
    assert "compose_run_one_shot(" in provision
    assert "POSTGRES_HOST=postgres" in provision
    assert "provision_managed_db.py" in provision
    assert "PASSWORD" not in provision
    migrate = _fn_body(source, "migrate_managed_database")
    assert "FACTORIX_SCHEMA_MODE=migrate-only" in migrate
    assert "PASSWORD" not in migrate
    # Runtime verify never receives installation.env (admin/migrator stay out).
    verify = _fn_body(source, "verify_managed_runtime")
    assert "--env-from-file" not in verify
    assert "compose_run_one_shot(" not in verify
    assert "schema_guard" in verify and "verify" in verify
    assert "PASSWORD" not in verify


def test_maintenance_jobs_are_not_extra_persistent_services() -> None:
    source = LIFECYCLE.read_text(encoding="utf-8")
    services = re.search(r"pub const SERVICES: \[&str; (\d+)\] = \[(.*?)\];", source, re.S)
    assert services is not None and int(services.group(1)) == 4
    assert set(re.findall(r'"([a-z]+)"', services.group(2))) == {"app", "tdengine", "rabbitmq", "postgres"}
    compose = COMPOSE.read_text(encoding="utf-8")
    services_block = compose[compose.index("\nservices:\n") : compose.index("\nvolumes:\n")]
    service_names = re.findall(r"^  ([a-z][a-z0-9-]*):$", services_block, re.M)
    assert set(service_names) == {"postgres", "rabbitmq", "tdengine", "app"}


def test_app_runtime_compose_has_no_admin_or_migrator_credentials_and_no_runtime_migration() -> None:
    compose = COMPOSE.read_text(encoding="utf-8")
    app_block = compose[compose.index("\n  app:\n") : compose.index("\nvolumes:\n")]
    assert "FACTORIX_SECURITY_PROFILE: managed" in app_block
    assert "FACTORIX_SCHEMA_MODE: verify" in app_block
    for forbidden in (
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_APP_PASSWORD",
        "POSTGRES_MIGRATOR_PASSWORD",
        "FACTORIX_MIGRATION_DATABASE_URL",
    ):
        assert forbidden not in app_block, forbidden
    assert "alembic upgrade" not in app_block
    assert "env_from_file" not in app_block
    assert "secrets:" not in app_block