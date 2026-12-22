"""I-010: the native installer refuses a changed package and never mutates unowned state.

``apps/bootstrap`` is a native crate and cannot be exercised in-process from the Python
suite, so these checks pin the contract at its two real boundaries: the package the
installer accepts (cross-checked against ``tools.release.packaging``) and the ordering
and guarding of the operations it performs. Nothing here starts Docker or an install.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "apps" / "bootstrap" / "src"
DIST = ROOT / "infrastructure" / "distribution"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

INSTALLATION = "installation.rs"
REGISTRY = "registry.rs"
LIFECYCLE = "lifecycle/mod.rs"
CLI = "cli.rs"
CONFIGURATION = "configuration.rs"


def read(name: str) -> str:
    return (BOOTSTRAP / name).read_text(encoding="utf-8")


def schema() -> dict:
    return json.loads((DIST / "configuration.schema.json").read_text(encoding="utf-8"))


def struct_fields(source: str) -> set[str]:
    body = re.search(r"pub struct Settings \{(.*?)\n\}", source, re.S)
    assert body is not None, "Settings struct is missing"
    return set(re.findall(r"pub (\w+):", body.group(1)))


def enum_variants(source: str, name: str) -> set[str]:
    body = re.search(rf"pub enum {name} \{{(.*?)\n\}}", source, re.S)
    assert body is not None, f"{name} enum is missing"
    snake = lambda value: re.sub(r"(?<!^)(?=[A-Z])", "_", value).lower()
    return {snake(match) for match in re.findall(r"^\s+([A-Z][A-Za-z0-9]*),$", body.group(1), re.M)}


def test_native_settings_match_the_distribution_schema() -> None:
    source = read(CONFIGURATION)
    properties = schema()["properties"]
    assert struct_fields(source) == set(properties)
    assert enum_variants(source, "AccessMode") == set(properties["access_mode"]["enum"])
    assert "unless-stopped" in properties["restart_policy"]["enum"]
    assert '"unless-stopped"' in source, "the native default restart policy must stay explicit"


def test_plan_and_settings_reject_unknown_fields() -> None:
    source = read(CONFIGURATION)
    assert source.count("deny_unknown_fields") >= 2
    assert schema()["additionalProperties"] is False


def test_package_checksum_is_verified_before_any_mutation() -> None:
    source = read(INSTALLATION)
    install = source[source.index("pub fn install(") : source.index("fn run_setup(")]
    checksum = install.index("p.fingerprint()? == plan.package_sha256")
    assert "Package changed since plan review" in install
    preflight = install.index("Preflight has unresolved required checks")
    assert checksum < preflight, "the package identity is checked before preflight"
    for mutation in ("r.init()", 'r.lock("local-daemon")', "host::secure_dir(&root)", "registry::write("):
        assert preflight < install.index(mutation), mutation


def test_changed_package_is_refused_for_repair_and_resume() -> None:
    source = read(INSTALLATION)
    assert "Repair and resume require the exact original release package" in source
    setup = source[source.index("fn run_setup(") : source.index("fn finish(")]
    assert setup.index("package.fingerprint()? == i.plan.package_sha256") < setup.index("package.load(d)?")
    assert 'matches!(action, "repair" | "resume")' in read(CLI)


def test_package_is_anchored_on_the_checksum_list_it_ships() -> None:
    from tools.release.packaging import CHECKSUMS, REQUIRED

    assert CHECKSUMS == "release/SHA256SUMS.txt"
    assert 'p.join("release/SHA256SUMS.txt")' in read(CLI)
    assert CHECKSUMS in REQUIRED


def test_installer_reads_only_payload_files_the_builder_ships() -> None:
    from tools.release.packaging import REQUIRED

    source = read(INSTALLATION)
    packaged = set(re.findall(r'p\.root\.join\("([^"]+)"\)', source))
    assert packaged, "the installer must take deployment inputs from the package"
    assert packaged <= REQUIRED, sorted(packaged - REQUIRED)
    assert "compose.template.yaml" not in "".join(
        path.read_text(encoding="utf-8") for path in BOOTSTRAP.rglob("*.rs")
    ), "the installer must copy the packaged deployment file, not render a template"


def test_managed_state_writes_are_atomic_and_private() -> None:
    source = read(REGISTRY)
    for token in ("create_new(true)", ".mode(0o600)", "fs::rename(&temp, p)", "remove_file(&temp)", "no_links(parent)"):
        assert token in source, token
    assert source.index("f.sync_all()") < source.index("fs::rename(&temp, p)")


def test_managed_paths_refuse_links_and_oversized_metadata() -> None:
    source = read(REGISTRY)
    assert "!metadata.file_type().is_symlink()" in source
    assert "0x400" in source, "Windows reparse points must be rejected as well"
    assert "16 * 1024 * 1024" in source
    assert "no_links(p)?;" in source


def test_manager_copy_is_verified_before_use() -> None:
    source = read(REGISTRY)
    manager = source[source.index("pub fn install_manager(") : source.index("pub fn update_index(")]
    assert "64 * 1024 * 1024" in manager
    assert "Existing Manager is not recognized. No overwrite was attempted" in manager
    assert "Manager executable failed integrity verification" in manager
    assert "0o700" in manager


def test_uninstall_preserves_data_unless_explicitly_requested() -> None:
    source = read(LIFECYCLE)
    volumes = re.search(r"pub const VOLUMES: \[&str; (\d+)\] = \[(.*?)\];", source, re.S)
    assert volumes is not None
    names = re.findall(r'"([a-z-]+)"', volumes.group(2))
    assert int(volumes.group(1)) == len(names) == 5
    assert set(names) == {"pg-data", "rmq-data", "td-data", "td-log", "app-data"}
    plan = source[source.index("pub fn uninstall_plan(") : source.index("pub fn uninstall(")]
    assert '"keep_data"' in plan and '"delete_data"' in plan
    assert '"secure_erase":false' in plan
    assert plan.count("check_owned(") >= 2, "every removed object must be verified as installer-owned"
    assert "Data volume has an unrelated attachment; deletion blocked" in plan
    remove = source[source.index("pub fn uninstall(") :]
    assert remove.index("if delete_data {") < remove.index('"volume", "rm"')


def test_uninstall_requires_a_confirmed_plan_and_records_preservation() -> None:
    source = read(INSTALLATION)
    assert "Uninstall plan changed or was not confirmed; review again" in source
    assert "confirmed_plan == Some(value_fingerprint(&o)?.as_str())" in source
    assert "REMOVED_RUNTIME_DATA_PRESERVED" in read(LIFECYCLE)


def test_failed_setup_is_recorded_for_recovery() -> None:
    source = read(INSTALLATION)
    finish = source[source.index("fn finish(") :]
    assert '"RECOVERY_REQUIRED"' in finish
    assert '"FAILED"' in finish
    assert "j.save(root)?" in finish
    assert "needs recovery at" in finish


def test_installer_never_prunes_global_docker_state() -> None:
    combined = "".join(path.read_text(encoding="utf-8") for path in BOOTSTRAP.rglob("*.rs"))
    for token in ("prune", "--force", "down --volumes", "down -v"):
        assert token not in combined, f"the installer must not run {token!r}"
    assert '"system", "df"' not in combined, "avoid daemon-wide volume scans on busy hosts"
    storage = read(INSTALLATION)
    assert 'o["host_available_bytes"] = json!(fs2::available_space(&root)?)' in storage
    assert 'o["host_capacity_bytes"] = json!(fs2::total_space(&root)?)' in storage


def test_cleanup_reports_protected_resources() -> None:
    source = read(INSTALLATION)
    cleanup = source[source.index('"cleanup" =>'):]
    assert "NO_ELIGIBLE_RESOURCES" in cleanup
    assert "protected" in cleanup


def test_lifecycle_actions_are_a_closed_set() -> None:
    source = read(INSTALLATION)
    manage = source[source.index("pub fn manage(") : source.index("pub fn value_fingerprint(")]
    assert 'anyhow::bail!("Unknown lifecycle action")' in manage
    for action in ('"stop"', '"start"', '"restart"', '"repair"', '"resume"', '"uninstall"', '"cleanup"'):
        assert action in manage, action


@pytest.mark.parametrize("action", ["uninstall-preview", "cleanup-preview", "resources", "storage"])
def test_previews_do_not_take_the_write_lock(action: str) -> None:
    source = read(INSTALLATION)
    manage = source[source.index("pub fn manage(") : source.index("pub fn value_fingerprint(")]
    preview = manage.index(action)
    assert preview < manage.index('r.lock("local-daemon")'), f"{action} must stay read-only"
