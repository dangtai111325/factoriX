"""X-004: the offline distribution inputs are consistent, protected and clean.

Every check reads ``infrastructure/distribution`` only. The Compose template is
interpolated with a throwaway fixture environment through ``docker compose config``,
which is a client-side render: no container, image, network, volume or running
installation is created, started, stopped or removed.
"""

from __future__ import annotations

import ast
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "infrastructure" / "distribution"
COMPOSE = DIST / "compose.template.yaml"
CATALOG = DIST / "service-catalog.yaml"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REQUIRED_VARIABLE = re.compile(r"\$\{([A-Z][A-Z0-9_]*):\?required\}")
FIXTURE_VALUES = {
    "FX_HTTP_BIND": "127.0.0.1",
    "FX_HTTPS_BIND": "127.0.0.1",
    "FX_HTTP_PORT": "18080",
    "FX_HTTPS_PORT": "18443",
}
FORBIDDEN_LAUNCHER_TOKENS = ("prune", "down -v", "--volumes", "rm -rf", "rmdir /s ", "del /f")


@functools.lru_cache(maxsize=None)
def artifact(name: str) -> dict:
    return json.loads((DIST / name).read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=None)
def catalog() -> dict:
    """The catalog is maintained as JSON; YAML stays supported if that changes."""
    text = CATALOG.read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        yaml = pytest.importorskip("yaml", reason="service catalog is YAML")
        return yaml.safe_load(text)


def required_variables() -> dict[str, str]:
    """Give every required variable a deterministic value so the render is hermetic."""
    names = set(REQUIRED_VARIABLE.findall(COMPOSE.read_text(encoding="utf-8")))
    names.update(
        {
            "FACTORIX_DATABASE_URL",
            "FACTORIX_RABBITMQ_URL",
            "FACTORIX_TDENGINE_DSN",
            "FACTORIX_DATA_KEY",
            "FACTORIX_BOOTSTRAP_TOKEN",
        }
    )
    return {name: FIXTURE_VALUES.get(name, f"fixture-{name.lower()}") for name in sorted(names)}


@pytest.mark.parametrize("name", sorted(p.name for p in DIST.glob("*.json")))
def test_every_artifact_declares_its_version(name: str) -> None:
    data = artifact(name)
    assert isinstance(data, dict), f"{name} must contain a JSON object"
    if name == "configuration.schema.json":
        assert data["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert data["title"].endswith("v1")
        return
    key = "policy_version" if name == "defaults.json" else "schema_version"
    assert data.get(key) == 1, f"{name} must declare {key} 1"


def test_every_catalog_service_is_locked_or_built() -> None:
    services = catalog()["services"]
    locked = set(artifact("image-lock.json")["images"])
    assert catalog()["probe_image_service"] in locked, (
        "the image that probes the Docker daemon must already be local, so it needs a pinned copy"
    )
    for name, spec in services.items():
        assert ("build_from" in spec) != (name in locked), name


def test_image_lock_pins_every_shipped_dependency_image() -> None:
    lock = artifact("image-lock.json")
    shippable = {name for name, spec in catalog()["services"].items() if "build_from" not in spec}
    assert set(lock["images"]) == shippable
    assert lock["platform"] == "linux/amd64"
    for name, entry in lock["images"].items():
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", entry["image_id"]), name
        repository, _, tag = entry["source"].rpartition(":")
        assert repository and tag and tag != "latest", f"{name} needs an explicit local tag"
        digest = entry["image_id"].removeprefix("sha256:")[:8]
        assert entry["alias"] == f"factorix-deps/{name}:{tag}-{digest}", name


def test_logging_policy_matches_the_resource_policy() -> None:
    policy = artifact("resource-policy.json")
    assert policy["global_prune"] is False
    assert policy["protect_unknown_resources"] is True
    assert policy["protect_persistent_data_by_default"] is True
    assert policy["protect_preexisting_images"] is True
    text = COMPOSE.read_text(encoding="utf-8")
    assert f'max-size: "{policy["logging"]["max_size"]}"' in text
    assert re.search(rf'max-file:\s*"?{policy["logging"]["max_file"]}"?', text), "max-file"
    assert f'driver: {policy["logging"]["driver"]}' in text


def test_defaults_fit_the_configuration_schema() -> None:
    defaults = artifact("defaults.json")
    schema = artifact("configuration.schema.json")
    properties = schema["properties"]
    assert schema["additionalProperties"] is False
    for key, field in (("http_port_range", "http_port"), ("https_port_range", "https_port")):
        low, high = defaults[key]
        assert properties[field]["minimum"] <= low < high <= properties[field]["maximum"], key
    assert defaults["access_mode"] in properties["access_mode"]["enum"]
    assert defaults["restart_policy"] in properties["restart_policy"]["enum"]
    assert defaults["access_mode"] == "local_only", "the shipped default must stay local-only"


def test_project_versions_and_lockfiles_agree() -> None:
    bootstrap = ROOT / "apps/bootstrap"
    version = tomllib.loads((bootstrap / "Cargo.toml").read_text())["package"]["version"]
    lock = tomllib.loads((bootstrap / "Cargo.lock").read_text())
    assert [item["version"] for item in lock["package"] if item["name"] == "factorixctl"] == [version]
    for name in ("center", "acquisition"):
        project = tomllib.loads((ROOT / "apps" / name / "pyproject.toml").read_text())
        assert project["project"]["version"] == version
    console = ast.parse((ROOT / "apps/center/src/factorix/transport/app.py").read_text(encoding="utf-8"))
    fallback = next(node.value for node in console.body if isinstance(node, ast.Assign)
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "_CONSOLE_VERSION")
    assert ast.literal_eval(fallback) == version
    web = ROOT / "apps/web"
    assert json.loads((web / "package.json").read_text())["version"] == version
    npm = json.loads((web / "package-lock.json").read_text())
    assert npm["version"] == npm["packages"][""]["version"] == version


def test_clean_state_baseline_matches_the_shipped_migration_head() -> None:
    from tools.release.manifest import alembic_head

    allowlist = artifact("clean-state-allowlist.json")
    assert alembic_head(ROOT) == allowlist["baseline_alembic_head"]


def test_clean_state_expects_no_customer_data() -> None:
    allowlist = artifact("clean-state-allowlist.json")
    assert allowlist["postgres"]["other_public_tables"] == "empty"
    assert allowlist["postgres"]["before_first_run"]["exact"] == {"alembic_version": 1, "archive_retention_state": 1}
    assert allowlist["tdengine"] == {"customer_samples": 0, "customer_snapshots": 0}
    assert allowlist["rabbitmq"]["message_backlog"] == 0
    assert allowlist["spool"]["pending_rows"] == 0


def test_retention_policy_protects_active_and_pinned_releases() -> None:
    policy = artifact("retention-policy.json")
    assert policy["qualified_unpinned_releases"] == 3
    assert policy["failed_staging_hours"] == 24
    assert policy["protect_active_operations"] is True
    assert policy["protect_pinned_releases"] is True
    assert policy["installer_logs_days"] > 0
    assert policy["installer_logs_max_bytes"] > 0


def test_retention_default_matches_the_shipped_policy() -> None:
    import inspect

    from tools.release.retention import retention_candidates

    default = inspect.signature(retention_candidates).parameters["limit"].default
    assert default == artifact("retention-policy.json")["qualified_unpinned_releases"]


def test_notices_quote_the_exact_pinned_images() -> None:
    lock = artifact("image-lock.json")
    notices = (DIST / "templates" / "THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
    notes = (DIST / "templates" / "RELEASE-NOTES.md").read_text(encoding="utf-8")
    tdengine = lock["images"]["tdengine"]
    assert tdengine["source"] in notices
    assert tdengine["image_id"] in notices
    assert tdengine["image_id"] in notes, "release notes must quote the same image ID as the notice"
    for license_text in ("PostgreSQL License", "MPL-2.0", "AGPLv3", "LicenseRef-TAOSData-Commercial"):
        assert license_text in notices, license_text
    assert "Docker Desktop is not included" in notices


def test_installer_documents_are_version_and_commit_substituted() -> None:
    for name in ("README.md", "RELEASE-NOTES.md"):
        text = (DIST / "templates" / name).read_text(encoding="utf-8")
        assert "@VERSION@" in text, name
        assert "@COMMIT@" in text, name
    assert "licenses/THIRD-PARTY-NOTICES.txt" in (DIST / "templates" / "README.md").read_text(encoding="utf-8")


def test_launchers_never_remove_host_state() -> None:
    linux = (DIST / "launchers" / "setup-linux.sh").read_text(encoding="utf-8")
    windows = (DIST / "launchers" / "setup-windows.cmd").read_text(encoding="utf-8")
    combined = f"{linux}\n{windows}"
    for token in FORBIDDEN_LAUNCHER_TOKENS:
        assert token not in combined, f"launchers must not run {token!r}"
    assert "set -euo pipefail" in linux
    assert "-L " in linux, "the Linux launcher must refuse a symlinked executable"
    assert "Setup-Windows.exe" in windows


def test_distribution_inputs_carry_no_secrets_or_canaries() -> None:
    from tools.release.source import scan_source

    scan_source(DIST)


@pytest.fixture(scope="module")
def compose_cli():
    for command in (("docker", "compose"), ("docker-compose",)):
        if shutil.which(command[0]) is None:
            continue
        probe = subprocess.run([*command, "version"], capture_output=True, text=True)
        if probe.returncode == 0:
            return command
    pytest.skip("no docker compose CLI is available; the render contract cannot run")


def render(compose_cli, tmp_path: Path, *, drop: str | None = None):
    environment = required_variables()
    if drop is not None:
        environment.pop(drop)
    env_file = tmp_path / "render.env"
    env_file.write_text("".join(f"{key}={value}\n" for key, value in environment.items()), encoding="utf-8")
    # The render must see the fixture only: the test process sets FACTORIX_* defaults
    # for the application suite, and Compose ranks the shell environment above --env-file.
    base = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL") if key in os.environ}
    return environment, subprocess.run(
        [*compose_cli, "--file", str(COMPOSE), "--env-file", str(env_file), "config", "--format", "json"],
        cwd=str(DIST),
        capture_output=True,
        text=True,
        env=base,
    )


def test_rendering_fails_when_a_required_value_is_missing(compose_cli, tmp_path: Path) -> None:
    _, result = render(compose_cli, tmp_path, drop="FX_APP_IMAGE")
    assert result.returncode != 0
    assert "FX_APP_IMAGE" in result.stdout + result.stderr


def test_rendered_compose_is_complete_and_local(compose_cli, tmp_path: Path) -> None:
    environment, result = render(compose_cli, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "${" not in result.stdout
    document = json.loads(result.stdout)
    services = document["services"]
    assert set(services) == set(catalog()["services"])
    assert document["name"] == environment["FX_PROJECT_NAME"]
    pg_environment = document["services"]["postgres"]["environment"]
    assert pg_environment["POSTGRES_INITDB_ARGS"] == "--auth-host=scram-sha-256"
    assert pg_environment["POSTGRES_HOST_AUTH_METHOD"] == "scram-sha-256"
    assert pg_environment["POSTGRES_USER"] == "factorix"
    assert pg_environment["POSTGRES_APP_PASSWORD"] == environment["POSTGRES_APP_PASSWORD"]
    assert pg_environment["POSTGRES_MIGRATOR_PASSWORD"] == environment["POSTGRES_MIGRATOR_PASSWORD"]
    assert pg_environment["POSTGRES_OWNER_ROLE"] == "factorix_owner"
    assert pg_environment["POSTGRES_APP_USER"] == "factorix_app"
    assert pg_environment["POSTGRES_MIGRATOR_USER"] == "factorix_migrator"

    rabbitmq_probe = " ".join(services["rabbitmq"]["healthcheck"]["test"])
    assert "nc -z 127.0.0.1 5672" in rabbitmq_probe
    assert "wget -q --spider http://127.0.0.1:15672/" in rabbitmq_probe
    assert "rabbitmq-diagnostics" not in rabbitmq_probe

    for name, service in services.items():
        spec = catalog()["services"][name]
        assert service["image"] == environment[spec["image_variable"]], name
        assert service["platform"] == "linux/amd64", name
        assert service["pull_policy"] == "never", f"{name} must not pull at installation time"
        assert service["restart"] == environment.get("FX_RESTART_POLICY", "unless-stopped"), name
        volumes = service.get("volumes", [])
        if name == "app":
            controls = [v for v in volumes if v["target"] == "/run/factorix-update"]
            assert len(controls) == 1
            control = controls[0]
            assert control["type"] == "bind" and control["read_only"] is True
            assert Path(control["source"]).name == "update-control"
            assert not control.get("bind", {}).get("create_host_path", False)
            volumes = [v for v in volumes if v is not control]
        mounts = {(mount["source"], mount["target"]) for mount in volumes}
        assert mounts == set(spec["mounts"].items()), name
        healthcheck = " ".join(str(part) for part in service["healthcheck"]["test"])
        assert spec["healthcheck"] in healthcheck, name
        labels = service["labels"]
        assert labels["com.factorix.managed"] == "true", name
        assert labels["com.factorix.resource-type"] == name, name
        assert labels["com.factorix.instance-id"] == environment["FX_INSTANCE_ID"], name
        assert labels["com.factorix.provisioning-id"] == environment["FX_PROVISIONING_ID"], name
        assert labels["com.factorix.release-version"] == environment["FX_RELEASE_VERSION"], name
        assert service["logging"]["driver"] == artifact("resource-policy.json")["logging"]["driver"], name

    app = services["app"]
    assert app["environment"]["FACTORIX_ENVIRONMENT"] == "production"
    assert app["environment"]["FACTORIX_SECURITY_PROFILE"] == "managed"
    assert app["environment"]["FACTORIX_SCHEMA_MODE"] == "verify"
    assert app["environment"]["FACTORIX_COLLECTOR_MODE"] == "acquisition"
    # Runtime app credentials are read-only file mounts, never direct container env values.
    expected_secret_files = {
        "database-url": ("FACTORIX_DATABASE_URL_FILE", environment["FACTORIX_DATABASE_URL"]),
        "rabbitmq-url": ("FACTORIX_RABBITMQ_URL_FILE", environment["FACTORIX_RABBITMQ_URL"]),
        "tdengine-dsn": ("FACTORIX_TDENGINE_DSN_FILE", environment["FACTORIX_TDENGINE_DSN"]),
        "data-key": ("FACTORIX_DATA_KEY_FILE", environment["FACTORIX_DATA_KEY"]),
        "bootstrap-token": ("FACTORIX_BOOTSTRAP_TOKEN_FILE", environment["FACTORIX_BOOTSTRAP_TOKEN"]),
    }
    for name, (file_key, _) in expected_secret_files.items():
        assert app["environment"][file_key] == f"/run/secrets/{name}"
        assert Path(document["secrets"][name]["file"]).parts[-2:] == ("runtime-secrets", name)
    assert "file: ./runtime-secrets/database-url" in COMPOSE.read_text(encoding="utf-8")
    expected_secret_names = set(expected_secret_files) | {"update-secret"}
    assert app["environment"]["FACTORIX_UPDATE_INSTANCE_ID"] == environment["FX_INSTANCE_ID"]
    assert app["environment"]["FACTORIX_UPDATE_SECRET_FILE"] == "/run/secrets/update-secret"
    assert Path(document["secrets"]["update-secret"]["file"]).name == "update-secret"
    assert {entry["source"] for entry in app["secrets"]} == expected_secret_names
    assert {entry["target"] for entry in app["secrets"]} == expected_secret_names
    assert set(document["secrets"]) == expected_secret_names
    for secret_key in (
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_APP_PASSWORD",
        "POSTGRES_MIGRATOR_PASSWORD",
        "FACTORIX_MIGRATION_DATABASE_URL",
        "FACTORIX_DATABASE_URL",
        "FACTORIX_RABBITMQ_URL",
        "FACTORIX_TDENGINE_DSN",
        "FACTORIX_DATA_KEY",
        "FACTORIX_UPDATE_SECRET",
        "FACTORIX_BOOTSTRAP_TOKEN",
    ):
        assert secret_key not in app["environment"], secret_key
    for _, (_, secret_value) in expected_secret_files.items():
        assert secret_value not in json.dumps(app), "credential leaked into rendered app service"
    assert {port["published"] for port in app["ports"]} == {environment["FX_HTTP_PORT"], environment["FX_HTTPS_PORT"]}

    for name, volume in document["volumes"].items():
        assert volume["external"] is True, f"{name} must stay installer-owned"
        declared = re.search(
            r"^  %s: \{external: true, name: '\$\{([A-Z0-9_]+):\?required\}'\}$" % re.escape(name),
            COMPOSE.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        assert declared is not None, f"{name} must be declared external through a required variable"
        assert volume["name"] == environment[declared.group(1)], name
        assert declared.group(1).endswith("_VOLUME"), name
    assert document["networks"]["factorix-net"]["external"] is True
    assert "docker.sock" not in result.stdout
    assert "privileged" not in result.stdout



def test_dependency_lock_has_exact_platform_manifest_and_config_pins() -> None:
    lock = artifact("image-lock.json")
    assert lock["schema_version"] == 1
    assert lock["platform"] == "linux/amd64"
    for service in ("postgres", "rabbitmq", "tdengine"):
        entry = lock["images"][service]
        for key in ("image_id", "manifest_digest", "config_digest"):
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", entry[key]), (service, key)
        assert entry["config_digest"] != entry["manifest_digest"], service
        assert entry["source"].rpartition(":")[2] != "latest", service


def test_online_dependency_templates_are_distinct_honest_and_versioned() -> None:
    online = DIST / "templates" / "online"
    for name in ("README.md", "README.html", "RELEASE-NOTES.md", "THIRD-PARTY-NOTICES.txt"):
        assert (online / name).is_file(), name
    for name in ("README.md", "RELEASE-NOTES.md"):
        text = (online / name).read_text(encoding="utf-8")
        assert "@VERSION@" in text and "@COMMIT@" in text, name
    readme = (online / "README.md").read_text(encoding="utf-8")
    notices = (online / "THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
    notes = (online / "RELEASE-NOTES.md").read_text(encoding="utf-8")
    assert "does not bundle PostgreSQL, RabbitMQ or TDengine" in readme
    assert "requests the exact pinned `tdengine/tsdb:3.4.3.9`" in readme
    assert "No dependency image is bundled or redistributed" in readme
    assert "This ZIP does not bundle PostgreSQL, RabbitMQ, TDengine" in notices
    assert "Setup requests this image directly from official Docker Hub" in notices
    assert "not bundled or redistributed" in notices
    assert "LicenseRef-TAOSData-Commercial" in notices
    lock = artifact("image-lock.json")
    tdengine = lock["images"]["tdengine"]
    assert tdengine["source"] in notices and tdengine["manifest_digest"] in notices
    assert tdengine["config_digest"] in notices
    assert tdengine["config_digest"] in notes
    assert "not bundled or redistributed" in notes
