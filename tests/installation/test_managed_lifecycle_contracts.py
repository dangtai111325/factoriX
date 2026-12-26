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


def test_lifecycle_fresh_install_runs_provision_migrate_verify_in_order() -> None:
    source = LIFECYCLE.read_text(encoding="utf-8")
    body = _fn_body(source, "start_core")
    stages = [
        body.index('j.stage(root, "StartingDatabases")?'),
        body.index("if managed_database_bootstrap_allowed(bootstrap, j) {"),
        body.index('j.stage(root, "ProvisioningDatabase")?'),
        body.index('j.stage(root, "MigratingDatabase")?'),
        body.index('j.stage(root, "VerifyingDatabaseRuntime")?'),
        body.index('j.stage(root, "StartingApplication")?'),
    ]
    assert stages == sorted(stages)
    branch_start = body.index("if managed_database_bootstrap_allowed(bootstrap, j) {")
    branch_end = body.index("\n    }\n", branch_start)
    branch = body[branch_start:branch_end]
    assert "provision_managed_database(d, root, i, j)?;" in branch
    assert "migrate_managed_database(d, root, i, j)?;" in branch
    assert branch.index("provision_managed_database") < branch.index("migrate_managed_database")
    assert branch_end < body.index('j.stage(root, "VerifyingDatabaseRuntime")?')
    assert "verify_managed_runtime(d, root, i, j)" in body
    assert body.index("verify_managed_runtime(d, root, i, j)") < body.index(
        'j.stage(root, "StartingApplication")?'
    )
    # Regular start/restart/exact repair paths never contain the mutating maintenance calls.
    outside = body[:branch_start] + body[branch_end:]
    assert "provision_managed_database(" not in outside
    assert "migrate_managed_database(" not in outside


def test_lifecycle_bootstrap_is_reserved_for_exact_fresh_install_journal() -> None:
    source = LIFECYCLE.read_text(encoding="utf-8")
    guard_start = source.index("fn managed_database_bootstrap_allowed(")
    guard_end = source.index("\npub fn manifest(", guard_start)
    helper = source[guard_start:guard_end]
    assert "bootstrap == DatabaseBootstrap::FreshInstall" in helper
    assert 'j.kind == "install"' in helper
    assert 'j.state == "IN_PROGRESS"' in helper
    installation = (ROOT / "apps" / "bootstrap" / "src" / "installation.rs").read_text(encoding="utf-8")
    assert 'action == "resume" && j.kind == "install" && j.state != "COMPLETE"' in installation
    setup = installation[installation.index("fn run_setup(") : installation.index("fn finish(")]
    assert "lifecycle::DatabaseBootstrap::FreshInstall" in setup
    assert "lifecycle::DatabaseBootstrap::VerifyOnly" in setup
    assert "lifecycle::start(d, root, i, j, bootstrap)" in setup


def test_dockerfile_ships_managed_database_provisioning_assets() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY infrastructure/postgres /opt/factorix/infrastructure/postgres" in dockerfile
    copies = [
        line.split()[1:]
        for line in dockerfile.replace(chr(92) + "\n", " ").splitlines()
        if line.startswith("COPY ") and line.endswith(" /opt/factorix/infrastructure/docker/")
    ]
    assert copies and {item for copy in copies for item in copy[:-1]} == {
        f"infrastructure/docker/{name}"
        for name in ("entrypoint.sh", "backup.sh", "bootstrap_db.py", "provision_managed_db.py", "serve.py")
    }
    assert "COPY infrastructure/docker " not in dockerfile
    assert "backup_appliance.ps1" not in dockerfile
    for relative in (
        "infrastructure/postgres/002_managed_roles.sql",
        "infrastructure/postgres/003_managed_grants.sql",
        "infrastructure/docker/provision_managed_db.py",
    ):
        assert (ROOT / relative).is_file(), relative


def test_lifecycle_one_shots_use_protected_env_file_and_are_transient() -> None:
    source = LIFECYCLE.read_text(encoding="utf-8")
    helper = _fn_body(source, "compose_run_one_shot")
    for token in ('"run"', '"--rm"', '"--no-deps"', '"--pull"', '"never"', '"--env-from-file"'):
        assert token in helper, token
    provision = _fn_body(source, "provision_managed_database")
    assert "run_packaged_maintenance_job(" in provision
    assert "compose_run_one_shot(" in provision
    assert '("POSTGRES_HOST", "postgres")' in provision
    assert "provision_managed_db.py" in provision
    assert "PASSWORD" not in provision
    migrate = _fn_body(source, "migrate_managed_database")
    assert "run_packaged_maintenance_job(" in migrate
    assert "compose_run_one_shot(" in migrate
    assert '("FACTORIX_SCHEMA_MODE", "migrate-only")' in migrate
    assert "migrate-managed" in migrate
    assert "PASSWORD" not in migrate
    # Runtime verify never receives installation.env (admin/migrator stay out).
    assert "PROVISION_MAINTENANCE_ENV_KEYS" in provision
    assert "MIGRATION_MAINTENANCE_ENV_KEYS" in migrate
    assert "projected_maintenance_env" in source
    assert "write_maintenance_env" in source
    packaged = _fn_body(source, "run_packaged_maintenance_job")
    for token in (
        '"--rm"', '"--pull"', '"never"', '"--network"', '"--read-only"',
        '"--user"', '"65534:65534"', '"--cap-drop"', '"ALL"',
        '"--security-opt"', '"no-new-privileges"', '"--tmpfs"',
        "/tmp:rw,noexec,nosuid,size=16m,mode=1777",
        "/data:rw,noexec,nosuid,size=16m,mode=1777",
        '"--env-file"', '"--entrypoint"', "reconcile_maintenance_jobs(",
    ):
        assert token in packaged, token
    for forbidden in ("--volume", '"--mount"', '"--publish"', '"--privileged"', "app-data", "/run/secrets", "_FILE"):
        assert forbidden not in packaged, forbidden
    assert "compose_run_one_shot(\n        d, root, &i.plan.project" in provision
    assert "compose_run_one_shot(\n        d, root, &i.plan.project" in migrate
    assert "compromised" not in source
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
    for direct in (
        "FACTORIX_DATABASE_URL:",
        "FACTORIX_RABBITMQ_URL:",
        "FACTORIX_TDENGINE_DSN:",
        "FACTORIX_DATA_KEY:",
        "FACTORIX_BOOTSTRAP_TOKEN:",
    ):
        assert direct not in app_block, direct
    for file_key, name in (
        ("FACTORIX_DATABASE_URL_FILE", "database-url"),
        ("FACTORIX_RABBITMQ_URL_FILE", "rabbitmq-url"),
        ("FACTORIX_TDENGINE_DSN_FILE", "tdengine-dsn"),
        ("FACTORIX_DATA_KEY_FILE", "data-key"),
        ("FACTORIX_BOOTSTRAP_TOKEN_FILE", "bootstrap-token"),
    ):
        assert f"{file_key}: /run/secrets/{name}" in app_block
    assert "secrets:" in app_block

def test_edge_worker_credential_gate_uses_shared_secret_file_loader() -> None:
    entrypoint = (ROOT / "infrastructure" / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'from factorix_core.secret_files import SecretError, resolve_secret' in entrypoint
    assert 'resolve_secret(name)' in entrypoint
    assert '-z "${FACTORIX_RABBITMQ_URL:-}"' not in entrypoint
    assert '-z "${FACTORIX_TDENGINE_DSN:-}"' not in entrypoint
