"""G4 release-tooling slice: minimal python-tuf static channels.

All tests are offline: temporary local directories and a loopback HTTP server on
an ephemeral 127.0.0.1 port. No external network, registry, GHCR or live service
is contacted. Test Ed25519 signing keys are ephemeral and generated per test.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import shutil
import sys
import threading
import zipfile

import pytest
from securesystemslib.signer import CryptoSigner
from tuf.api import exceptions as tuf_exc
from tuf.api.metadata import MetaFile, Metadata, TargetFile
from tuf.ngclient import Updater

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import channel as ch  # noqa: E402
from tools.release import channel_client, channel_publish, cli, inventory, manifest, packaging, retention  # noqa: E402
from tools.release.channel_store import (  # noqa: E402
    CasConflict,
    ImmutableConflict,
    StaticRepositoryStore,
    StoreError,
    target_storage_relpath,
)

VERSION = "1.0.0-beta.1"
VERSION2 = "1.0.0-beta.2"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
SERVICES = ("postgres", "rabbitmq", "tdengine")


@pytest.fixture(autouse=True)
def _no_loopback_proxy(monkeypatch):
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def make_key_file(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    signer = CryptoSigner.generate_ed25519()
    path = directory / f"{name}.pem"
    path.write_bytes(signer.private_bytes)
    path.chmod(0o600)
    return path


def make_key_set(base: Path, prefix: str) -> dict[str, Path]:
    keys = base / prefix
    return {role: make_key_file(keys, f"{prefix}-{role}") for role in ch.ROLES}


def load_signers(paths: dict[str, Path | list[Path]], roles=("targets", "snapshot", "timestamp")) -> dict[str, list]:
    result = {}
    for role in roles:
        raw = paths.get(role)
        if raw is None:
            continue
        items = raw if isinstance(raw, list) else [raw]
        result[role] = [ch.load_signer(Path(item)) for item in items]
    return result


def copy_pinned_root(repo: Path, channel: str, destination: Path, *, version: int = 1) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(repo / channel / "metadata" / f"{version}.root.json", destination)
    destination.chmod(0o600)
    return destination


def init_channel(
    tmp_path: Path,
    repo: Path,
    channel: str = "staging",
    *,
    prefix: str | None = None,
    thresholds: dict[str, int] | None = None,
    now: datetime | None = None,
    ttls: dict[str, timedelta] | None = None,
    extra_keys: dict[str, list[Path]] | None = None,
) -> tuple[Path, dict[str, Path | list[Path]], Path]:
    prefix = prefix or channel
    key_paths: dict[str, Path | list[Path]] = make_key_set(tmp_path / "keys", prefix)
    if extra_keys:
        for role, paths in extra_keys.items():
            existing = key_paths.get(role)
            items = existing if isinstance(existing, list) else ([existing] if existing else [])
            key_paths[role] = items + list(paths)
    role_signers = load_signers(key_paths, roles=ch.ROLES)
    result = ch.initialize_repository(
        repo,
        channel,
        role_signers=role_signers,
        thresholds=thresholds,
        apply=True,
        now=now,
        ttls=ttls,
    )
    assert result["status"] == "initialized"
    pinned = copy_pinned_root(repo, channel, tmp_path / "pinned" / f"{prefix}-{channel}-root.json")
    return repo, key_paths, pinned


def tree_snapshot(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            result[path.relative_to(root).as_posix()] = path.read_bytes()
    return result


def payload_files() -> dict[str, bytes]:
    return {
        "Setup-Windows.exe": b"MZ fixture",
        "setup-windows.cmd": b"@echo off\r\n",
        "setup-linux.sh": b"#!/usr/bin/env bash\nexit 0\n",
        "bin/factorixctl-linux-amd64": b"\x7fELF fixture",
        "deployment/compose.yaml": b"services: {}\n",
        "deployment/configuration.schema.json": b'{"schema_version": 1}\n',
        "deployment/defaults.json": b'{"policy_version": 1}\n',
        "deployment/clean-state-allowlist.json": b'{"schema_version": 1}\n',
        "deployment/resource-policy.json": b'{"schema_version": 1}\n',
        "deployment/retention-policy.json": b'{"schema_version": 1}\n',
        "release/build-info.json": b'{"schema_version": 1}\n',
        "images/factorix-images.tar.gz": b"\x1f\x8b fixture",
        "licenses/THIRD-PARTY-NOTICES.txt": b"notices\n",
        "README.md": b"readme\n",
        "README.html": b"<html></html>\n",
        "RELEASE-NOTES.md": b"notes\n",
    }


def _write_sidecar_and_index(output_root: Path, zip_path: Path, version: str, entry_update: dict | None = None) -> None:
    raw = zip_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    sidecar = zip_path.with_suffix(zip_path.suffix + ".sha256")
    sidecar.write_text(f"{digest}  {zip_path.name}\n", encoding="ascii")
    index = inventory.read_index(output_root) if (output_root / "release-index.json").exists() else {"schema_version": 1, "releases": {}}
    entry = index["releases"].setdefault(version, {})
    entry.update({"sha256": digest})
    if entry_update:
        entry.update(entry_update)
    inventory.write_index(output_root, index)


def seed_release(
    output_root: Path,
    build_root: Path,
    version: str = VERSION,
    *,
    state: str = "qualified",
    qualification: dict | None = None,
    source_commit: str = COMMIT,
    pinned: bool = False,
    distributed: bool = False,
    active_channels: list[str] | None = None,
    qualified_at: str = "2026-12-14T00:00:00+00:00",
    marker: str | None = None,
    profile: str = "offline",
) -> tuple[Path, dict]:
    qualified = output_root / "qualified"
    qualified.mkdir(parents=True, mode=0o700, exist_ok=True)
    release_dir = qualified / version
    release_dir.mkdir(mode=0o700, exist_ok=True)
    bundle_root = build_root / version / f"FactoriX-{version}"
    bundle_root.mkdir(parents=True, exist_ok=True)
    files = payload_files()
    if marker is not None:
        files["README.md"] = marker.encode("utf-8")
    for rel, data in files.items():
        target = bundle_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    images = {
        service: {
            "alias": f"factorix-deps/{service}:{version}",
            "image_id": "sha256:" + hashlib.sha256(service.encode()).hexdigest(),
        }
        for service in SERVICES
    }
    images["app"] = {
        "alias": f"factorix/appliance:{version}",
        "image_id": "sha256:" + hashlib.sha256(b"app").hexdigest(),
        "manifest_digest": "sha256:" + hashlib.sha256(f"manifest-{version}".encode()).hexdigest(),
    }
    if profile == "online":
        for service in SERVICES:
            images[service]["manifest_digest"] = "sha256:" + hashlib.sha256(f"manifest-{version}-{service}".encode()).hexdigest()
    meta = manifest.make_manifest(ROOT, version, source_commit, images, packaging=profile)
    manifest.dump(bundle_root / "release/manifest.json", meta)
    lines = sorted(
        f"{packaging.digest(path)}  {path.relative_to(bundle_root).as_posix()}\n"
        for path in bundle_root.rglob("*")
        if path.is_file()
    )
    (bundle_root / packaging.CHECKSUMS).write_text("".join(lines), encoding="utf-8")
    zip_name = f"FactoriX-{version}-linux-amd64-{profile}.zip"
    zip_path = release_dir / zip_name
    packaging.make_zip(bundle_root, zip_path)
    entry = {
        "state": state,
        "source_commit": source_commit,
        "sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
        "pinned": pinned,
        "distributed": distributed,
        "started_at": "2026-12-14T00:00:00+00:00",
        "compatibility": {"minimum_agent": "1.0.0", "minimum_config_schema": 1},
    }
    if active_channels is not None:
        entry["active_channels"] = active_channels
    if state == "qualified":
        entry["qualified_at"] = qualified_at
        entry["platform_qualification"] = qualification or {"linux": "PASS", "windows": "PASS"}
    index = inventory.read_index(output_root) if (output_root / "release-index.json").exists() else {"schema_version": 1, "releases": {}}
    index["releases"][version] = entry
    inventory.write_index(output_root, index)
    return zip_path, entry


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return


@contextmanager
def serve_channel(channel_dir: Path):
    handler = functools.partial(_QuietHandler, directory=str(channel_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"http://127.0.0.1:{port}/metadata/", f"http://127.0.0.1:{port}/targets/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def make_updater(metadata_url: str, target_url: str, base: Path, bootstrap: bytes) -> Updater:
    metadata_dir = base / "metadata"
    target_dir = base / "targets"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    return Updater(
        metadata_dir=str(metadata_dir),
        metadata_base_url=metadata_url,
        target_dir=str(target_dir),
        target_base_url=target_url,
        bootstrap=bootstrap,
    )


def refresh_pointer(meta_url: str, target_url: str, cache: Path, bootstrap: bytes, channel_name: str = "staging"):
    updater = make_updater(meta_url, target_url, cache, bootstrap)
    updater.refresh()
    pointer_path = ch.pointer_target_path(channel_name)
    info = updater.get_targetinfo(pointer_path)
    assert info is not None
    pointer_file = cache / "downloaded-pointer.json"
    updater.download_target(info, str(pointer_file))
    pointer = json.loads(pointer_file.read_bytes())
    return updater, pointer


def publish_simple(tmp_path: Path, repo: Path, key_paths: dict[str, Path | list[Path]], version: str = VERSION, channel: str = "staging", now: datetime | None = None) -> dict:
    output_root = tmp_path / "releases"
    if not (output_root / "release-index.json").exists() or version not in inventory.read_index(output_root)["releases"]:
        seed_release(output_root, tmp_path / "builds", version)
    return channel_publish.publish_release(
        output_root,
        version,
        repository=repo,
        channel=channel,
        signers=load_signers(key_paths),
        apply=True,
        now=now or utc_now(),
    )


def _make_corrupt_valid_zip(zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path) as source:
        entries = [(item.filename, item.external_attr, source.read(item.filename)) for item in source.infolist()]
    temporary = zip_path.with_name("corrupt-tmp.zip")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, attr, data in entries:
            if name.endswith("/README.md"):
                data = b"tampered payload\nextra bytes\n"
            info = zipfile.ZipInfo(name)
            info.external_attr = attr
            target.writestr(info, data)
    temporary.replace(zip_path)


def test_requirements_file_pins_release_only_tuf_stack() -> None:
    requirements = (ROOT / "tools/release/requirements-release.txt").read_text(encoding="utf-8")
    for line in (
        "tuf==7.0.1",
        "securesystemslib==1.6.0",
        "urllib3==2.8.1",
        "cryptography==50.0.2",
        "cffi==2.1.1",
        "pycparser==3.12",
    ):
        assert line in requirements.splitlines()


def test_tuf_repository_init_layout_and_cli_dry_run(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    keys = make_key_set(tmp_path / "keys", "init")
    cli_args = [
        "--output-root",
        str(tmp_path / "releases"),
        "channel",
        "init",
        "--repository",
        str(repo),
        "--channel",
        "staging",
    ]
    for role, path in keys.items():
        cli_args.extend([f"--{role}-key", str(path)])
    assert cli.main(cli_args) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["status"] == "planned"
    assert planned["dry_run"] is True
    assert not repo.exists()

    assert cli.main(cli_args + ["--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["status"] == "initialized"
    assert applied["dry_run"] is False
    metadata = repo / "staging" / "metadata"
    assert {p.name for p in metadata.iterdir() if p.is_file()} == {
        "1.root.json",
        "root.json",
        "1.targets.json",
        "1.snapshot.json",
        "timestamp.json",
    }
    assert (repo.stat().st_mode & 0o077) == 0
    assert ((repo / "staging").stat().st_mode & 0o077) == 0
    assert (metadata.stat().st_mode & 0o077) == 0
    for path in metadata.iterdir():
        assert path.stat().st_mode & 0o077 == 0
        Metadata.from_bytes(path.read_bytes())


def test_staging_publish_valid_update_over_http_and_readonly_cli(tmp_path: Path, capsys) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    zip_path, entry = seed_release(output_root, tmp_path / "builds", VERSION)
    index_before = (output_root / "release-index.json").read_bytes()
    repo_before = tree_snapshot(repo)

    planned = channel_publish.publish_release(
        output_root, VERSION, repository=repo, channel="staging", apply=False, now=utc_now()
    )
    assert planned["status"] == "planned"
    assert planned["dry_run"] is True
    assert planned["channel"] == "staging"
    assert planned["sequence"] == 1
    provenance_path = ch.package_provenance_target_path(VERSION, "linux/amd64")
    assert "put_target_stream:" in " ".join(planned["planned_operations"])
    assert f"put_target_bytes:{provenance_path}" in planned["planned_operations"]
    assert (output_root / "release-index.json").read_bytes() == index_before
    assert tree_snapshot(repo) == repo_before

    assert cli.main([
        "--output-root", str(output_root), "publish", "--version", VERSION,
        "--repository", str(repo), "--channel", "staging",
    ]) == 0
    cli_plan = json.loads(capsys.readouterr().out)
    assert cli_plan["dry_run"] is True
    assert cli_plan["status"] == "planned"
    assert cli_plan["channel"] == "staging"
    assert (output_root / "release-index.json").read_bytes() == index_before
    assert tree_snapshot(repo) == repo_before

    result = channel_publish.publish_release(
        output_root,
        VERSION,
        repository=repo,
        channel="staging",
        signers=load_signers(key_paths),
        apply=True,
        now=utc_now(),
    )
    assert result["status"] == "published"
    assert result["channel"] == "staging"
    assert result["sequence"] == 1
    assert result["dry_run"] is False
    assert result["targets_version"] == 2
    assert result["snapshot_version"] == 2
    assert result["timestamp_version"] == 2
    assert result["source_commit"] == COMMIT
    assert result["platform"] == "linux/amd64"
    assert result["artifact"]["length"] == zip_path.stat().st_size
    assert result["artifact"]["sha256"] == entry["sha256"]
    assert result["oci"]["reference"] == f"factorix/appliance:{VERSION}"
    assert result["oci"]["manifest_digest"].startswith("sha256:")
    assert result["oci"]["config_identity"].startswith("sha256:")
    assert result["compatibility"] == {"minimum_agent": "1.0.0", "minimum_config_schema": 1}
    assert [entry["role"] for entry in result["writes"] if entry["kind"] == "metadata"] == [
        "targets",
        "snapshot",
        "timestamp",
    ]
    assert [entry["kind"] for entry in result["writes"][:3]] == ["target", "target", "target"]
    assert any(entry["kind"] == "target" and entry["target"] == provenance_path for entry in result["writes"])
    assert (repo.stat().st_mode & 0o077) == 0
    assert ((repo / "staging" / "targets").stat().st_mode & 0o077) == 0

    channel_dir = repo / "staging"
    with serve_channel(channel_dir) as (meta_url, target_url):
        cache = tmp_path / "http-cache"
        updater = make_updater(meta_url, target_url, cache, pinned.read_bytes())
        updater.refresh()
        pointer_info = updater.get_targetinfo(ch.pointer_target_path("staging"))
        assert pointer_info is not None
        pointer_file = cache / "pointer.json"
        updater.download_target(pointer_info, str(pointer_file))
        pointer = ch.validate_pointer(json.loads(pointer_file.read_bytes()), expected_channel="staging")
        assert pointer["action"] == "publish"
        assert pointer["sequence"] == 1
        assert pointer["version"] == VERSION
        assert pointer["source_commit"] == COMMIT
        assert pointer["artifact"] == result["artifact"]
        assert pointer["oci"] == result["oci"]

        release_info = updater.get_targetinfo(pointer["release_target"])
        assert release_info is not None
        release_file = cache / "release.json"
        updater.download_target(release_info, str(release_file))
        release_bytes = release_file.read_bytes()
        assert hashlib.sha256(release_bytes).hexdigest() == pointer["release_metadata_sha256"]
        release = ch.validate_release_metadata(json.loads(release_bytes), expected_version=VERSION, expected_platform="linux/amd64")
        assert release["artifact"] == result["artifact"]
        assert release["oci"] == result["oci"]

        artifact_path = ch.artifact_target_path(VERSION, "linux/amd64", release["artifact"]["name"])
        artifact_info = updater.get_targetinfo(artifact_path)
        assert artifact_info is not None
        artifact_file = cache / "artifact.zip"
        updater.download_target(artifact_info, str(artifact_file))
        assert artifact_file.read_bytes() == zip_path.read_bytes()
        provenance_info = updater.get_targetinfo(provenance_path)
        assert provenance_info is not None
        provenance_file = cache / "package-provenance.json"
        updater.download_target(provenance_info, str(provenance_file))
        provenance = json.loads(provenance_file.read_bytes())
        assert set(provenance) == {
            "schema_version",
            "artifact_sha256",
            "release_metadata_sha256",
            "manifest_sha256",
            "package_fingerprint",
            "compose_sha256",
        }
        with zipfile.ZipFile(zip_path) as archive:
            archive_root = f"FactoriX-{VERSION}"
            raw_manifest = archive.read(f"{archive_root}/release/manifest.json")
            raw_checksums = archive.read(f"{archive_root}/release/SHA256SUMS.txt")
            raw_compose = archive.read(f"{archive_root}/deployment/compose.yaml")
        expected_provenance = {
            "schema_version": 1,
            "artifact_sha256": result["artifact"]["sha256"],
            "release_metadata_sha256": pointer["release_metadata_sha256"],
            "manifest_sha256": hashlib.sha256(raw_manifest).hexdigest(),
            "package_fingerprint": hashlib.sha256(raw_checksums).hexdigest(),
            "compose_sha256": hashlib.sha256(raw_compose).hexdigest(),
        }
        assert provenance == expected_provenance
        assert ch.validate_package_provenance(
            provenance,
            expected_artifact_sha256=result["artifact"]["sha256"],
            expected_release_metadata_sha256=pointer["release_metadata_sha256"],
        ) == expected_provenance
        assert updater._trusted_set.targets.version == 2
        assert updater._trusted_set.snapshot.version == 2
        assert updater._trusted_set.timestamp.version == 2

        repo_before_cli = tree_snapshot(repo)
        index_before_cli = (output_root / "release-index.json").read_bytes()
        assert cli.main([
            "--output-root", str(output_root), "channel", "verify",
            "--repository", str(repo), "--root", str(pinned), "--channel", "staging",
            "--version", VERSION, "--platform", "linux/amd64",
            "--sha256", result["artifact"]["sha256"], "--oci-digest", result["oci"]["manifest_digest"],
        ]) == 0
        verified = json.loads(capsys.readouterr().out)
        assert verified["verified"] is True
        assert verified["action"] == "publish"
        assert verified["channel"] == "staging"
        assert verified["version"] == VERSION
        assert verified["artifact_verified"] is True
        assert verified["targets_version"] == 2

        assert cli.main([
            "--output-root", str(output_root), "channel", "inspect",
            "--repository", str(repo), "--root", str(pinned), "--channel", "staging",
            "--version", VERSION, "--platform", "linux/amd64",
        ]) == 0
        inspected = json.loads(capsys.readouterr().out)
        assert inspected["verified"] is True
        assert inspected["artifact_verified"] is False
        assert inspected["release"]["oci"]["config_identity"] == result["oci"]["config_identity"]
        assert tree_snapshot(repo) == repo_before_cli
        assert (output_root / "release-index.json").read_bytes() == index_before_cli


def test_package_provenance_rejects_tampering_and_legacy_repo_reads(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    first = publish_simple(tmp_path, repo, key_paths, VERSION)
    store = StaticRepositoryStore(repo)
    channel_dir = repo / "staging"
    provenance_path = ch.package_provenance_target_path(VERSION, "linux/amd64")
    state = channel_publish._verify_state_chain(store, "staging")
    assert state is not None
    assert state.package_provenance is not None
    provenance = state.package_provenance
    assert provenance["artifact_sha256"] == first["artifact"]["sha256"]
    provenance_bytes = ch.encode_json(provenance)
    provenance_sha = hashlib.sha256(provenance_bytes).hexdigest()
    storage_file = channel_dir / target_storage_relpath(provenance_path, provenance_sha)
    assert storage_file.is_file()
    original_bytes = storage_file.read_bytes()

    with pytest.raises(ch.MetadataError):
        ch.validate_package_provenance(
            {**provenance, "schema_version": True},
            expected_artifact_sha256=provenance["artifact_sha256"],
            expected_release_metadata_sha256=provenance["release_metadata_sha256"],
        )
    with pytest.raises(ch.MetadataError):
        ch.validate_package_provenance(
            {**provenance, "unexpected": 1},
            expected_artifact_sha256=provenance["artifact_sha256"],
            expected_release_metadata_sha256=provenance["release_metadata_sha256"],
        )
    with pytest.raises(ch.MetadataError):
        ch.validate_package_provenance(
            provenance,
            expected_artifact_sha256="0" * 64,
            expected_release_metadata_sha256=provenance["release_metadata_sha256"],
        )

    storage_file.chmod(0o600)
    storage_file.write_bytes(original_bytes[:-1] + b" ")
    with pytest.raises(channel_publish.PublicationError, match="Invalid package provenance target"):
        channel_publish._verify_state_chain(store, "staging")
    storage_file.unlink()
    with pytest.raises(channel_publish.PublicationError, match="Package provenance target file is missing"):
        channel_publish._verify_state_chain(store, "staging")
    storage_file.write_bytes(original_bytes)
    storage_file.chmod(0o600)

    state = channel_publish._verify_state_chain(store, "staging")
    assert state is not None
    signers = load_signers(key_paths)

    def resign_without_provenance(current) -> None:
        tuf_repo = ch.StaticTUFRepository(
            store,
            "staging",
            signers,
            now=utc_now(),
            expected_latest_sha={"root": current.latest_sha.get("root"), "timestamp": current.latest_sha.get("timestamp")},
        )
        with tuf_repo.edit_targets() as targets:
            del targets.targets[provenance_path]
        changed, _ = tuf_repo.do_snapshot()
        assert changed
        changed, _ = tuf_repo.do_timestamp()
        assert changed

    resign_without_provenance(state)
    legacy_state = channel_publish._verify_state_chain(store, "staging")
    assert legacy_state is not None
    assert legacy_state.package_provenance is None
    inspected = channel_client.inspect_channel(repo, "staging", pinned, expected_version=VERSION)
    assert inspected["verified"] is True
    legacy_repo_bytes = tree_snapshot(repo)
    legacy_plan = channel_publish.publish_release(
        output_root, VERSION, repository=repo, channel="staging", apply=False, now=utc_now()
    )
    assert legacy_plan["status"] == "unchanged"
    assert tree_snapshot(repo) == legacy_repo_bytes

    bad_provenance = {**provenance, "compose_sha256": "f" * 64}
    bad_bytes = ch.encode_json(bad_provenance)
    store.put_target_bytes("staging", provenance_path, bad_bytes)
    tuf_repo = ch.StaticTUFRepository(
        store,
        "staging",
        signers,
        now=utc_now(),
        expected_latest_sha={"root": legacy_state.latest_sha.get("root"), "timestamp": legacy_state.latest_sha.get("timestamp")},
    )
    with tuf_repo.edit_targets() as targets:
        targets.targets[provenance_path] = ch.TargetFile.from_data(provenance_path, bad_bytes)
    changed, _ = tuf_repo.do_snapshot()
    assert changed
    changed, _ = tuf_repo.do_timestamp()
    assert changed
    state = channel_publish._verify_state_chain(store, "staging")
    assert state is not None
    assert state.package_provenance == bad_provenance
    with pytest.raises(channel_publish.PublicationError, match="package provenance does not match"):
        channel_publish.publish_release(
            output_root, VERSION, repository=repo, channel="staging", apply=False, now=utc_now()
        )


def test_idempotent_publish_and_immutable_target_refusal(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    first = publish_simple(tmp_path, repo, key_paths, VERSION)
    assert first["status"] == "published"
    after_first = tree_snapshot(repo)
    index_after_first = (tmp_path / "releases/release-index.json").read_bytes()

    second = publish_simple(tmp_path, repo, key_paths, VERSION)
    assert second["status"] == "unchanged"
    assert second["sequence"] == 1
    assert tree_snapshot(repo) == after_first
    assert (tmp_path / "releases/release-index.json").read_bytes() == index_after_first

    # Replace the qualified artifact for the same version with different content.
    other_root = tmp_path / "other-releases"
    replacement_zip, _ = seed_release(other_root, tmp_path / "other-builds", VERSION, marker="changed payload\n")
    qualified_zip = tmp_path / "releases" / "qualified" / VERSION / replacement_zip.name
    qualified_zip.write_bytes(replacement_zip.read_bytes())
    _write_sidecar_and_index(tmp_path / "releases", qualified_zip, VERSION)
    with pytest.raises(channel_publish.PublicationError, match="different immutable target"):
        publish_simple(tmp_path, repo, key_paths, VERSION)
    assert tree_snapshot(repo) == after_first

    store = StaticRepositoryStore(repo)
    rel_key = "targets/artifacts/demo/immutable.bin"
    assert store.put_immutable_bytes("staging", rel_key, b"first") == "created"
    assert store.put_immutable_bytes("staging", rel_key, b"first") == "unchanged"
    with pytest.raises(ImmutableConflict):
        store.put_immutable_bytes("staging", rel_key, b"second")
    assert store.read_file("staging", rel_key) == b"first"


def test_tampered_metadata_and_pointer_target_signature_or_hash_rejected(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    publish_simple(tmp_path, repo, key_paths, VERSION)
    channel_dir = repo / "staging"
    timestamp_path = channel_dir / "metadata" / "timestamp.json"
    original_timestamp = timestamp_path.read_bytes()
    with serve_channel(channel_dir) as (meta_url, target_url):
        fresh = tmp_path / "baseline-cache"
        updater = make_updater(meta_url, target_url, fresh, pinned.read_bytes())
        updater.refresh()

        doc = json.loads(original_timestamp)
        doc["signed"]["version"] = doc["signed"]["version"] + 1
        timestamp_path.write_bytes(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode())
        tampered = make_updater(meta_url, target_url, tmp_path / "tampered-cache", pinned.read_bytes())
        with pytest.raises(tuf_exc.RepositoryError):
            tampered.refresh()
        timestamp_path.write_bytes(original_timestamp)

        pointer_files = list((channel_dir / "targets" / "channels" / "staging").glob("*.current.json"))
        assert len(pointer_files) == 1
        pointer_file = pointer_files[0]
        original_pointer = pointer_file.read_bytes()
        tampered_bytes = bytearray(original_pointer)
        tampered_bytes[len(tampered_bytes) // 2] ^= 0x01
        pointer_file.write_bytes(bytes(tampered_bytes))
        try:
            cache = tmp_path / "pointer-tamper-cache"
            updater = make_updater(meta_url, target_url, cache, pinned.read_bytes())
            updater.refresh()
            info = updater.get_targetinfo(ch.pointer_target_path("staging"))
            assert info is not None
            with pytest.raises(tuf_exc.LengthOrHashMismatchError):
                updater.download_target(info, str(cache / "pointer.json"))
        finally:
            pointer_file.write_bytes(original_pointer)


def test_wrong_root_unknown_key_and_invalid_bootstrap_rejected(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo", prefix="one")
    publish_simple(tmp_path, repo, key_paths, VERSION)
    other_repo, _, other_pinned = init_channel(tmp_path, tmp_path / "other-repo", prefix="two")
    channel_dir = repo / "staging"
    with serve_channel(channel_dir) as (meta_url, target_url):
        cache = tmp_path / "wrong-root-cache"
        updater = make_updater(meta_url, target_url, cache, other_pinned.read_bytes())
        with pytest.raises(tuf_exc.RepositoryError):
            updater.refresh()

        root_doc = json.loads(pinned.read_bytes())
        root_doc["signed"]["consistent_snapshot"] = False
        tampered_root = json.dumps(root_doc, sort_keys=True, separators=(",", ":")).encode()
        with pytest.raises(tuf_exc.RepositoryError):
            make_updater(meta_url, target_url, tmp_path / "bad-bootstrap-cache", tampered_root)


def test_expired_timestamp_and_root_metadata_rejected_over_http(tmp_path: Path) -> None:
    past = utc_now() - timedelta(days=2)
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo-ts", now=past)
    publish_simple(tmp_path, repo, key_paths, VERSION, now=past)
    with serve_channel(repo / "staging") as (meta_url, target_url):
        updater = make_updater(meta_url, target_url, tmp_path / "expired-ts-cache", pinned.read_bytes())
        with pytest.raises(tuf_exc.ExpiredMetadataError, match="timestamp"):
            updater.refresh()

    old = utc_now() - timedelta(days=400)
    repo2, key_paths2, pinned2 = init_channel(tmp_path, tmp_path / "repo-root", prefix="rootexp", now=old)
    publish_simple(tmp_path, repo2, key_paths2, VERSION, now=utc_now())
    with serve_channel(repo2 / "staging") as (meta_url, target_url):
        updater = make_updater(meta_url, target_url, tmp_path / "expired-root-cache", pinned2.read_bytes())
        with pytest.raises(tuf_exc.ExpiredMetadataError, match="root"):
            updater.refresh()


def test_rollback_and_mixed_metadata_versions_rejected_over_http(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    seed_release(output_root, tmp_path / "builds", VERSION2)
    publish_simple(tmp_path, repo, key_paths, VERSION)
    channel_dir = repo / "staging"
    backup_v1 = tmp_path / "channel-v1"
    shutil.copytree(channel_dir, backup_v1)

    cache = tmp_path / "rollback-cache"
    with serve_channel(channel_dir) as (meta_url, target_url):
        updater, pointer1 = refresh_pointer(meta_url, target_url, cache, pinned.read_bytes())
        assert pointer1["version"] == VERSION
        publish_simple(tmp_path, repo, key_paths, VERSION2)
        updater2, pointer2 = refresh_pointer(meta_url, target_url, cache, pinned.read_bytes())
        assert pointer2["version"] == VERSION2
        assert pointer2["sequence"] == 2

        # Mixed version: timestamp v3/snapshot v3 but targets metadata replaced with v2 bytes.
        mixed = tmp_path / "channel-mixed"
        shutil.copytree(channel_dir, mixed)
        old_targets = backup_v1 / "metadata" / "2.targets.json"
        new_targets = mixed / "metadata" / "3.targets.json"
        assert old_targets.exists() and new_targets.exists()
        new_targets.write_bytes(old_targets.read_bytes())
        with serve_channel(mixed) as (mixed_meta, mixed_target):
            mixed_updater = make_updater(mixed_meta, mixed_target, tmp_path / "mixed-cache", pinned.read_bytes())
            with pytest.raises(tuf_exc.RepositoryError):
                mixed_updater.refresh()

    # Rollback attack: serve the old v1 metadata to a client that cached v2.
    with serve_channel(backup_v1) as (old_meta, old_target):
        rollback_updater = make_updater(old_meta, old_target, cache, pinned.read_bytes())
        with pytest.raises(tuf_exc.BadVersionNumberError):
            rollback_updater.refresh()


def test_missing_metadata_and_mismatched_artifact_hash_length_rejected(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    publish_simple(tmp_path, repo, key_paths, VERSION)
    channel_dir = repo / "staging"
    with serve_channel(channel_dir) as (meta_url, target_url):
        # Artifact hash mismatch (same length).
        artifact_files = [p for p in (channel_dir / "targets" / "artifacts").rglob("*.zip")]
        assert len(artifact_files) == 1
        artifact_file = artifact_files[0]
        original = artifact_file.read_bytes()
        mutated = bytearray(original)
        mutated[len(mutated) // 2] ^= 0x01
        artifact_file.write_bytes(bytes(mutated))
        try:
            updater, pointer = refresh_pointer(meta_url, target_url, tmp_path / "hash-cache", pinned.read_bytes())
            info = updater.get_targetinfo(ch.artifact_target_path(VERSION, "linux/amd64", pointer["artifact"]["name"]))
            assert info is not None
            with pytest.raises(tuf_exc.LengthOrHashMismatchError):
                updater.download_target(info, str(tmp_path / "hash-cache" / "bad.zip"))
        finally:
            artifact_file.write_bytes(original)
        # Artifact length mismatch (truncated).
        artifact_file.write_bytes(original[:-1])
        try:
            updater, pointer = refresh_pointer(meta_url, target_url, tmp_path / "length-cache", pinned.read_bytes())
            info = updater.get_targetinfo(ch.artifact_target_path(VERSION, "linux/amd64", pointer["artifact"]["name"]))
            assert info is not None
            with pytest.raises(tuf_exc.LengthOrHashMismatchError):
                updater.download_target(info, str(tmp_path / "length-cache" / "short.zip"))
        finally:
            artifact_file.write_bytes(original)

    # Missing metadata files each fail closed through the real HTTP client.
    for missing in ("timestamp.json", "2.snapshot.json", "2.targets.json"):
        copy = tmp_path / f"missing-{missing.replace('.', '-')}"
        shutil.copytree(channel_dir, copy)
        (copy / "metadata" / missing).unlink()
        with serve_channel(copy) as (bad_meta, bad_target):
            updater = make_updater(bad_meta, bad_target, tmp_path / f"cache-{missing.replace('.', '-')}", pinned.read_bytes())
            with pytest.raises(tuf_exc.DownloadError):
                updater.refresh()

    # Missing pointer target file fails when downloading the verified target.
    copy = tmp_path / "missing-pointer"
    shutil.copytree(channel_dir, copy)
    for pointer_file in (copy / "targets" / "channels" / "staging").glob("*.current.json"):
        pointer_file.unlink()
    with serve_channel(copy) as (bad_meta, bad_target):
        cache = tmp_path / "cache-missing-pointer"
        updater = make_updater(bad_meta, bad_target, cache, pinned.read_bytes())
        updater.refresh()
        info = updater.get_targetinfo(ch.pointer_target_path("staging"))
        assert info is not None
        with pytest.raises(tuf_exc.DownloadError):
            updater.download_target(info, str(cache / "pointer.json"))


@pytest.mark.parametrize("kind", ["corrupt", "truncated"])
def test_corrupt_or_truncated_artifact_rejected_before_publish(tmp_path: Path, kind: str) -> None:
    repo, key_paths, _ = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    zip_path, _ = seed_release(output_root, tmp_path / "builds", VERSION)
    if kind == "truncated":
        raw = zip_path.read_bytes()
        zip_path.write_bytes(raw[: len(raw) // 2])
    else:
        _make_corrupt_valid_zip(zip_path)
    _write_sidecar_and_index(output_root, zip_path, VERSION)
    before = tree_snapshot(repo)
    with pytest.raises(channel_publish.PublicationError, match="ZIP verification failed"):
        publish_simple(tmp_path, repo, key_paths, VERSION)
    assert tree_snapshot(repo) == before


def test_index_digest_mismatch_rejected_before_publish(tmp_path: Path) -> None:
    repo, key_paths, _ = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    index = inventory.read_index(output_root)
    index["releases"][VERSION]["sha256"] = "0" * 64
    inventory.write_index(output_root, index)
    with pytest.raises(channel_publish.PublicationError, match="digest does not match"):
        publish_simple(tmp_path, repo, key_paths, VERSION)


@pytest.mark.parametrize(
    ("qualification", "state", "match"),
    [
        ({"linux": "PASS", "windows": "PASS"}, "candidate", "not qualified"),
        ({"linux": "PASS", "windows": "NOT_RUN"}, "qualified", "windows/amd64.*NOT_RUN"),
        ({"linux": "PASS", "windows": "FAIL"}, "qualified", "windows/amd64.*FAIL"),
        ({"linux": "NOT_RUN", "windows": "PASS"}, "qualified", "linux/amd64.*NOT_RUN"),
    ],
)
def test_qualification_gate_blocks_publish_before_any_writes(tmp_path: Path, qualification: dict, state: str, match: str) -> None:
    repo, key_paths, _ = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION, state=state, qualification=qualification)
    before = tree_snapshot(repo)
    with pytest.raises(channel_publish.QualificationError, match=match):
        publish_simple(tmp_path, repo, key_paths, VERSION)
    assert tree_snapshot(repo) == before


def test_cas_failure_preserves_previous_timestamp_and_retry_succeeds(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    seed_release(output_root, tmp_path / "builds", VERSION2)
    publish_simple(tmp_path, repo, key_paths, VERSION)
    channel_dir = repo / "staging"
    timestamp_path = channel_dir / "metadata" / "timestamp.json"
    old_timestamp = timestamp_path.read_bytes()

    class FailTimestampOnceStore(StaticRepositoryStore):
        fail_next = True

        def write_metadata(self, channel, role, version, data, *, expected_previous_sha256=None):
            if role == "timestamp" and self.fail_next:
                self.fail_next = False
                raise CasConflict("simulated timestamp CAS failure")
            return super().write_metadata(channel, role, version, data, expected_previous_sha256=expected_previous_sha256)

    failing_store = FailTimestampOnceStore(repo)
    with pytest.raises(CasConflict, match="simulated timestamp CAS failure"):
        channel_publish.publish_release(
            output_root,
            VERSION2,
            repository=failing_store,
            channel="staging",
            signers=load_signers(key_paths),
            apply=True,
            now=utc_now(),
        )
    assert timestamp_path.read_bytes() == old_timestamp
    index = inventory.read_index(output_root)
    assert index["releases"][VERSION]["active_channels"] == ["staging"]
    assert "active_channels" not in index["releases"][VERSION2]

    # The old timestamp still pins the old consistent-snapshot state.
    with serve_channel(channel_dir) as (meta_url, target_url):
        _, pointer = refresh_pointer(meta_url, target_url, tmp_path / "after-cas-cache", pinned.read_bytes())
        assert pointer["version"] == VERSION

    retry = channel_publish.publish_release(
        output_root,
        VERSION2,
        repository=StaticRepositoryStore(repo),
        channel="staging",
        signers=load_signers(key_paths),
        apply=True,
        now=utc_now(),
    )
    assert retry["status"] == "published"
    assert retry["sequence"] == 2
    assert retry["targets_version"] == 3
    assert retry["snapshot_version"] == 3
    assert retry["timestamp_version"] == 3
    with serve_channel(channel_dir) as (meta_url, target_url):
        _, pointer = refresh_pointer(meta_url, target_url, tmp_path / "retry-cache", pinned.read_bytes())
        assert pointer["version"] == VERSION2
        assert pointer["sequence"] == 2

    store = StaticRepositoryStore(repo)
    with pytest.raises(CasConflict):
        store.write_metadata("staging", "timestamp", 9, b"{}", expected_previous_sha256="0" * 64)


def test_withdraw_denies_target_is_idempotent_and_allows_new_release(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    seed_release(output_root, tmp_path / "builds", VERSION2)
    published = publish_simple(tmp_path, repo, key_paths, VERSION)
    channel_dir = repo / "staging"
    before_versions = (published["targets_version"], published["snapshot_version"], published["timestamp_version"])

    before_withdraw_plan = tree_snapshot(channel_dir)
    planned = channel_publish.withdraw_release(
        output_root, VERSION, repository=repo, channel="staging", apply=False, now=utc_now()
    )
    assert planned["status"] == "planned"
    assert planned["dry_run"] is True
    assert tree_snapshot(channel_dir) == before_withdraw_plan

    withdrawn = channel_publish.withdraw_release(
        output_root,
        VERSION,
        repository=repo,
        channel="staging",
        signers=load_signers(key_paths),
        apply=True,
        now=utc_now(),
    )
    assert withdrawn["status"] == "withdrawn"
    assert withdrawn["sequence"] == 2
    assert (withdrawn["targets_version"], withdrawn["snapshot_version"], withdrawn["timestamp_version"]) == (
        before_versions[0] + 1,
        before_versions[1] + 1,
        before_versions[2] + 1,
    )
    index = inventory.read_index(output_root)
    assert index["releases"][VERSION]["active_channels"] == []
    assert index["releases"][VERSION]["distributed"] is True

    with serve_channel(channel_dir) as (meta_url, target_url):
        cache = tmp_path / "withdraw-cache"
        updater, pointer = refresh_pointer(meta_url, target_url, cache, pinned.read_bytes())
        assert pointer["action"] == "withdraw"
        assert pointer["withdrawn_version"] == VERSION
        assert updater.get_targetinfo(ch.artifact_target_path(VERSION, "linux/amd64", f"FactoriX-{VERSION}-linux-amd64-offline.zip")) is None
        assert updater.get_targetinfo(ch.release_target_path(VERSION, "linux/amd64")) is None

    timestamp_before_retry = (channel_dir / "metadata" / "timestamp.json").read_bytes()
    retry = channel_publish.withdraw_release(
        output_root,
        VERSION,
        repository=repo,
        channel="staging",
        signers=load_signers(key_paths),
        apply=True,
        now=utc_now(),
    )
    assert retry["status"] == "unchanged"
    assert retry["sequence"] == 2
    assert (channel_dir / "metadata" / "timestamp.json").read_bytes() == timestamp_before_retry
    with pytest.raises(channel_publish.PublicationError, match="different version"):
        channel_publish.withdraw_release(
            output_root,
            VERSION2,
            repository=repo,
            channel="staging",
            signers=load_signers(key_paths),
            apply=True,
            now=utc_now(),
        )

    republished = publish_simple(tmp_path, repo, key_paths, VERSION2)
    assert republished["status"] == "published"
    assert republished["sequence"] == 3
    with serve_channel(channel_dir) as (meta_url, target_url):
        _, pointer = refresh_pointer(meta_url, target_url, tmp_path / "post-withdraw-cache", pinned.read_bytes())
        assert pointer["action"] == "publish"
        assert pointer["version"] == VERSION2
        assert pointer["sequence"] == 3


def _convert_channel_reference(channel_dir: Path, key_paths: dict[str, Path | list[Path]], old_channel: str, new_channel: str) -> None:
    """Test-only helper to turn a published copy into an existing reference for another channel name."""
    metadata_dir = channel_dir / "metadata"
    old_path = ch.pointer_target_path(old_channel)
    new_path = ch.pointer_target_path(new_channel)
    targets_md = Metadata.from_bytes((metadata_dir / "2.targets.json").read_bytes())
    old_info = targets_md.signed.targets.pop(old_path)
    old_file = channel_dir / "targets" / old_info.get_prefixed_paths()[0]
    pointer_doc = json.loads(old_file.read_bytes())
    pointer_doc["channel"] = new_channel
    pointer_bytes = ch.encode_json(pointer_doc)
    new_info = TargetFile.from_data(new_path, pointer_bytes)
    targets_md.signed.targets[new_path] = new_info
    new_file = channel_dir / "targets" / new_info.get_prefixed_paths()[0]
    new_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    new_file.write_bytes(pointer_bytes)
    new_file.chmod(0o600)
    old_file.unlink()
    try:
        old_file.parent.rmdir()
    except OSError:
        pass
    targets_md.signatures.clear()
    for signer in load_signers(key_paths)["targets"]:
        targets_md.sign(signer, append=True)
    targets_bytes = targets_md.to_bytes()
    (metadata_dir / "2.targets.json").write_bytes(targets_bytes)

    snapshot_md = Metadata.from_bytes((metadata_dir / "2.snapshot.json").read_bytes())
    snapshot_md.signed.meta["targets.json"] = MetaFile.from_data(2, targets_bytes, ["sha256"])
    snapshot_md.signatures.clear()
    for signer in load_signers(key_paths)["snapshot"]:
        snapshot_md.sign(signer, append=True)
    snapshot_bytes = snapshot_md.to_bytes()
    (metadata_dir / "2.snapshot.json").write_bytes(snapshot_bytes)

    timestamp_md = Metadata.from_bytes((metadata_dir / "timestamp.json").read_bytes())
    timestamp_md.signed.snapshot_meta = MetaFile.from_data(2, snapshot_bytes, ["sha256"])
    timestamp_md.signatures.clear()
    for signer in load_signers(key_paths)["timestamp"]:
        timestamp_md.sign(signer, append=True)
    (metadata_dir / "timestamp.json").write_bytes(timestamp_md.to_bytes())


def test_stable_writes_hard_denied_and_stable_reference_inspect_unchanged(tmp_path: Path) -> None:
    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    published = publish_simple(tmp_path, repo, key_paths, VERSION)

    # Simulate an existing stable reference (never written by this module) for read-only inspection.
    stable_dir = repo / "stable"
    shutil.copytree(repo / "staging", stable_dir)
    _convert_channel_reference(stable_dir, key_paths, "staging", "stable")
    stable_before = tree_snapshot(stable_dir)

    inspected = channel_client.inspect_channel(repo, "stable", pinned, expected_version=VERSION)
    assert inspected["verified"] is True
    assert inspected["channel"] == "stable"
    assert inspected["version"] == VERSION
    assert tree_snapshot(stable_dir) == stable_before

    for apply in (False, True):
        with pytest.raises(channel_publish.PolicyError, match="Stable"):
            channel_publish.publish_release(
                output_root,
                VERSION,
                repository=repo,
                channel="stable",
                signers=load_signers(key_paths) if apply else None,
                apply=apply,
                now=utc_now(),
            )
    with pytest.raises(channel_publish.PolicyError, match="Stable"):
        channel_publish.promote_release(
            output_root,
            VERSION,
            repository=repo,
            from_channel="staging",
            to_channel="stable",
            signers=load_signers(key_paths),
            apply=True,
            now=utc_now(),
        )
    with pytest.raises(channel_publish.PolicyError, match="Stable"):
        channel_publish.withdraw_release(
            output_root,
            VERSION,
            repository=repo,
            channel="stable",
            signers=load_signers(key_paths),
            apply=True,
            now=utc_now(),
        )
    with pytest.raises(channel_publish.PolicyError, match="Stable"):
        ch.initialize_repository(
            repo,
            "stable",
            role_signers=load_signers(key_paths, roles=ch.ROLES),
            apply=True,
            now=utc_now(),
        )
    with pytest.raises(channel_publish.PolicyError, match="Stable"):
        ch.rotate_root(
            repo,
            "stable",
            old_root_signers=[ch.load_signer(key_paths["root"])],
            new_root_signers=[ch.load_signer(key_paths["root"])],
            apply=True,
            now=utc_now(),
        )
    assert tree_snapshot(stable_dir) == stable_before
    assert published["channel"] == "staging"


def test_retention_protects_active_promoted_withdrawn_pinned_and_distributed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    staging_keys = make_key_set(tmp_path / "keys", "stg")
    internal_keys = make_key_set(tmp_path / "keys", "int")
    ch.initialize_repository(repo, "staging", role_signers=load_signers(staging_keys, roles=ch.ROLES), apply=True, now=utc_now())
    ch.initialize_repository(repo, "internal", role_signers=load_signers(internal_keys, roles=ch.ROLES), apply=True, now=utc_now())
    output_root = tmp_path / "releases"
    versions = {
        "published": "1.0.0-published",
        "promoted": "1.0.0-promoted",
        "withdrawn": "1.0.0-withdrawn",
        "pinned": "1.0.0-pinned",
        "active": "1.0.0-active",
        "free": "1.0.0-free",
    }
    day = 1
    for name, version in versions.items():
        seed_release(
            output_root,
            tmp_path / "builds",
            version,
            pinned=name == "pinned",
            active_channels=["staging"] if name == "active" else None,
            qualified_at=f"2026-12-{day:02d}T00:00:00+00:00",
        )
        day += 1

    publish_simple(tmp_path, repo, staging_keys, versions["published"])
    publish_simple(tmp_path, repo, staging_keys, versions["promoted"])
    promoted = channel_publish.promote_release(
        output_root,
        versions["promoted"],
        repository=repo,
        from_channel="staging",
        to_channel="internal",
        signers=load_signers(internal_keys),
        apply=True,
        now=utc_now(),
    )
    assert promoted["status"] == "promoted"
    assert promoted["channel"] == "internal"
    publish_simple(tmp_path, repo, staging_keys, versions["withdrawn"])
    channel_publish.withdraw_release(
        output_root,
        versions["withdrawn"],
        repository=repo,
        channel="staging",
        signers=load_signers(staging_keys),
        apply=True,
        now=utc_now(),
    )
    candidates = retention.retention_candidates(output_root, limit=0)
    assert [path.name for path in candidates] == [versions["free"]]
    index = inventory.read_index(output_root)
    assert index["releases"][versions["published"]]["active_channels"] == ["staging"]
    assert index["releases"][versions["promoted"]]["active_channels"] == ["internal", "staging"]
    assert index["releases"][versions["withdrawn"]]["active_channels"] == []
    assert index["releases"][versions["withdrawn"]]["distributed"] is True
    assert index["releases"][versions["pinned"]]["pinned"] is True
    assert index["releases"][versions["active"]]["active_channels"] == ["staging"]


def test_root_threshold_is_enforced_by_python_tuf_and_rotation_supported(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    key_paths = make_key_set(tmp_path / "keys", "rootthr")
    extra_root = make_key_file(tmp_path / "keys" / "rootthr", "rootthr-root-2")
    role_paths: dict[str, Path | list[Path]] = dict(key_paths)
    role_paths["root"] = [key_paths["root"], extra_root]
    role_signers = load_signers(role_paths, roles=ch.ROLES)
    result = ch.initialize_repository(
        repo,
        "staging",
        role_signers=role_signers,
        thresholds={"root": 2},
        apply=True,
        now=utc_now(),
    )
    assert result["thresholds"]["root"] == 2
    pinned = copy_pinned_root(repo, "staging", tmp_path / "pinned" / "rootthr-root.json")
    root_md = Metadata.from_bytes(pinned.read_bytes())
    assert len(root_md.signatures) == 2

    # python-tuf rejects a bootstrap root that only meets 1/2 threshold.
    root_doc = json.loads(pinned.read_bytes())
    root_doc["signatures"] = root_doc["signatures"][:1]
    bad_root = json.dumps(root_doc).encode()
    with pytest.raises(tuf_exc.UnsignedMetadataError, match="1/2"):
        Updater(
            metadata_dir=str(tmp_path / "bad-root-meta"),
            metadata_base_url="http://127.0.0.1:1/metadata/",
            target_dir=str(tmp_path / "bad-root-targets"),
            target_base_url="http://127.0.0.1:1/targets/",
            bootstrap=bad_root,
        )

    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    published = channel_publish.publish_release(
        output_root,
        VERSION,
        repository=repo,
        channel="staging",
        signers=load_signers(role_paths),
        apply=True,
        now=utc_now(),
    )
    assert published["status"] == "published"

    new_root_file = make_key_file(tmp_path / "keys" / "rootthr", "rootthr-root-new")
    old_signers = [ch.load_signer(key_paths["root"]), ch.load_signer(extra_root)]
    new_signer = ch.load_signer(new_root_file)
    rotated = ch.rotate_root(
        repo,
        "staging",
        old_root_signers=old_signers,
        new_root_signers=[new_signer],
        new_threshold=1,
        apply=True,
        now=utc_now(),
    )
    assert rotated["status"] == "rotated"
    assert rotated["root_version"] == 2
    assert (repo / "staging" / "metadata" / "2.root.json").exists()

    with serve_channel(repo / "staging") as (meta_url, target_url):
        cache = tmp_path / "rotated-client-cache"
        updater, pointer = refresh_pointer(meta_url, target_url, cache, pinned.read_bytes())
        assert pointer["version"] == VERSION
        assert (cache / "metadata" / "root_history" / "2.root.json").exists()

    # Rotation without old-root threshold fails closed and leaves root current.
    with pytest.raises(channel_publish.PublicationError, match="old root threshold"):
        ch.rotate_root(
            repo,
            "staging",
            old_root_signers=[old_signers[0]],
            new_root_signers=[ch.load_signer(key_paths["root"])],
            new_threshold=1,
            apply=True,
            now=utc_now(),
        )
    assert Metadata.from_bytes((repo / "staging" / "metadata" / "root.json").read_bytes()).signed.version == 2


def test_publisher_enforces_role_thresholds_and_authorized_keys_before_writes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    key_paths = make_key_set(tmp_path / "keys", "tthr")
    extra_target = make_key_file(tmp_path / "keys" / "tthr", "tthr-targets-2")
    role_paths: dict[str, Path | list[Path]] = dict(key_paths)
    role_paths["targets"] = [key_paths["targets"], extra_target]
    ch.initialize_repository(
        repo,
        "staging",
        role_signers=load_signers(role_paths, roles=ch.ROLES),
        thresholds={"targets": 2},
        apply=True,
        now=utc_now(),
    )
    pinned = copy_pinned_root(repo, "staging", tmp_path / "pinned" / "tthr-root.json")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    before = tree_snapshot(repo)

    partial_signers = {
        "targets": [ch.load_signer(key_paths["targets"])],
        "snapshot": [ch.load_signer(key_paths["snapshot"])],
        "timestamp": [ch.load_signer(key_paths["timestamp"])],
    }
    with pytest.raises(channel_publish.PolicyError, match="Insufficient authorized targets signing keys"):
        channel_publish.publish_release(
            output_root,
            VERSION,
            repository=repo,
            channel="staging",
            signers=partial_signers,
            apply=True,
            now=utc_now(),
        )
    assert tree_snapshot(repo) == before

    full_signers = {
        "targets": [ch.load_signer(key_paths["targets"]), ch.load_signer(extra_target)],
        "snapshot": [ch.load_signer(key_paths["snapshot"])],
        "timestamp": [ch.load_signer(key_paths["timestamp"])],
    }
    published = channel_publish.publish_release(
        output_root,
        VERSION,
        repository=repo,
        channel="staging",
        signers=full_signers,
        apply=True,
        now=utc_now(),
    )
    assert published["status"] == "published"
    with serve_channel(repo / "staging") as (meta_url, target_url):
        _, pointer = refresh_pointer(meta_url, target_url, tmp_path / "thr-cache", pinned.read_bytes())
        assert pointer["version"] == VERSION


def test_missing_tuf_dependency_fails_closed_with_clear_message(tmp_path: Path, monkeypatch) -> None:
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    monkeypatch.setattr(ch, "_TUF_IMPORT_ERROR", ImportError("simulated missing python-tuf"))
    with pytest.raises(ch.TufDependencyError, match="requirements-release.txt"):
        ch.initialize_repository(tmp_path / "repo", "staging", role_signers={}, apply=True)
    with pytest.raises(ch.TufDependencyError, match="requirements-release.txt"):
        channel_publish.publish_release(output_root, VERSION, repository=tmp_path / "repo", apply=True)
    with pytest.raises(ch.TufDependencyError, match="requirements-release.txt"):
        channel_publish.load_qualified_release(output_root, VERSION)
    with pytest.raises(ch.TufDependencyError, match="requirements-release.txt"):
        channel_client.verify_channel(tmp_path / "repo", "staging", tmp_path / "root.json")
    assert not (tmp_path / "repo").exists()


def test_streaming_artifact_reads_and_bounded_immutable_store(tmp_path: Path, monkeypatch) -> None:
    repo, key_paths, _ = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    zip_path, _ = seed_release(output_root, tmp_path / "builds", VERSION)
    zip_name = zip_path.name
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(self):
        if self.name == zip_name:
            raise AssertionError("artifact must be read through bounded streaming, not read_bytes")
        return original_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    result = channel_publish.publish_release(
        output_root,
        VERSION,
        repository=repo,
        channel="staging",
        signers=load_signers(key_paths),
        apply=True,
        now=utc_now(),
    )
    assert result["status"] == "published"
    monkeypatch.setattr(Path, "read_bytes", original_read_bytes)

    store = StaticRepositoryStore(repo)
    source = tmp_path / "source.bin"
    source.write_bytes(b"x" * 100)
    with pytest.raises(StoreError, match="does not match expected bounded length"):
        store.put_immutable_stream(
            "staging",
            "targets/bounded.bin",
            source,
            expected_length=101,
            expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            max_bytes=1024,
        )
    with pytest.raises(StoreError, match="size bound|does not match"):
        store.put_immutable_stream(
            "staging",
            "targets/bounded.bin",
            source,
            expected_length=100,
            expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            max_bytes=50,
        )
    with pytest.raises(StoreError, match="did not match its expected length/SHA-256"):
        store.put_immutable_stream(
            "staging",
            "targets/bounded.bin",
            source,
            expected_length=100,
            expected_sha256="0" * 64,
            max_bytes=1024,
        )
    assert store.read_file("staging", "targets/bounded.bin") is None

    # Publisher refuses oversized on-disk artifact before reading it.
    monkeypatch.setattr(ch, "MAX_ARTIFACT_BYTES", 10)
    before = tree_snapshot(repo)
    with pytest.raises(channel_publish.PublicationError, match="size bound"):
        channel_publish.load_qualified_release(output_root, VERSION)
    assert tree_snapshot(repo) == before


def test_cli_publish_promote_withdraw_and_stable_denial(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    staging_keys = make_key_set(tmp_path / "keys", "cli-stg")
    internal_keys = make_key_set(tmp_path / "keys", "cli-int")
    ch.initialize_repository(repo, "staging", role_signers=load_signers(staging_keys, roles=ch.ROLES), apply=True, now=utc_now())
    ch.initialize_repository(repo, "internal", role_signers=load_signers(internal_keys, roles=ch.ROLES), apply=True, now=utc_now())
    staging_pinned = copy_pinned_root(repo, "staging", tmp_path / "pinned" / "cli-staging-root.json")
    internal_pinned = copy_pinned_root(repo, "internal", tmp_path / "pinned" / "cli-internal-root.json")
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", VERSION)
    now_text = ch.format_utc(utc_now())

    def pub_args(apply: bool, channel: str = "staging", keys: dict[str, Path | list[Path]] | None = None):
        keys = keys or staging_keys
        args = [
            "--output-root", str(output_root), "publish", "--version", VERSION,
            "--repository", str(repo), "--channel", channel, "--now", now_text,
        ]
        if apply:
            args.append("--apply")
            raw_targets = keys["targets"]
            target_items = raw_targets if isinstance(raw_targets, list) else [raw_targets]
            for path in target_items:
                args.extend(["--targets-key", str(path)])
            args.extend([
                "--snapshot-key", str(keys["snapshot"]),
                "--timestamp-key", str(keys["timestamp"]),
            ])
        return args

    before_repo = tree_snapshot(repo)
    before_index = (output_root / "release-index.json").read_bytes()
    assert cli.main(pub_args(False)) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["dry_run"] is True
    assert planned["status"] == "planned"
    assert planned["channel"] == "staging"
    assert tree_snapshot(repo) == before_repo
    assert (output_root / "release-index.json").read_bytes() == before_index

    assert cli.main(pub_args(True)) == 0
    published = json.loads(capsys.readouterr().out)
    assert published["status"] == "published"
    assert published["channel"] == "staging"

    assert cli.main(pub_args(True)) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "unchanged"

    promote_dry_args = [
        "--output-root", str(output_root), "promote", "--version", VERSION,
        "--repository", str(repo), "--from-channel", "staging", "--to-channel", "internal",
        "--now", now_text,
    ]
    before_promote_dry = tree_snapshot(repo)
    before_index_dry = (output_root / "release-index.json").read_bytes()
    assert cli.main(promote_dry_args) == 0
    promote_plan = json.loads(capsys.readouterr().out)
    assert promote_plan["dry_run"] is True
    assert promote_plan["status"] == "planned"
    assert promote_plan["channel"] == "internal"
    assert tree_snapshot(repo) == before_promote_dry
    assert (output_root / "release-index.json").read_bytes() == before_index_dry

    promote_args = [
        "--output-root", str(output_root), "promote", "--version", VERSION,
        "--repository", str(repo), "--from-channel", "staging", "--to-channel", "internal",
        "--apply", "--targets-key", str(internal_keys["targets"]),
        "--snapshot-key", str(internal_keys["snapshot"]), "--timestamp-key", str(internal_keys["timestamp"]),
        "--now", now_text,
    ]
    assert cli.main(promote_args) == 0
    promoted = json.loads(capsys.readouterr().out)
    assert promoted["status"] == "promoted"
    assert promoted["channel"] == "internal"
    assert promoted["source_channel"] == "staging"

    assert cli.main([
        "--output-root", str(output_root), "channel", "verify",
        "--repository", str(repo), "--root", str(staging_pinned), "--channel", "staging",
        "--version", VERSION,
    ]) == 0
    verified_staging = json.loads(capsys.readouterr().out)
    assert verified_staging["verified"] is True
    assert verified_staging["action"] == "publish"

    assert cli.main([
        "--output-root", str(output_root), "channel", "verify",
        "--repository", str(repo), "--root", str(internal_pinned), "--channel", "internal",
        "--version", VERSION,
    ]) == 0
    verified_internal = json.loads(capsys.readouterr().out)
    assert verified_internal["action"] == "promote"

    withdraw_args = [
        "--output-root", str(output_root), "withdraw", "--version", VERSION,
        "--repository", str(repo), "--channel", "staging",
        "--apply", "--targets-key", str(staging_keys["targets"]),
        "--snapshot-key", str(staging_keys["snapshot"]), "--timestamp-key", str(staging_keys["timestamp"]),
        "--now", now_text,
    ]
    assert cli.main(withdraw_args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "withdrawn"
    assert cli.main([
        "--output-root", str(output_root), "channel", "verify",
        "--repository", str(repo), "--root", str(staging_pinned), "--channel", "staging",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "withdraw"

    stable_args = pub_args(True, channel="stable")
    assert cli.main(stable_args) == 1
    assert "Stable" in capsys.readouterr().err

    parser = cli.parser()
    parsed = parser.parse_args(["publish", "--version", VERSION, "--repository", str(repo)])
    assert parsed.channel == "staging"
    assert parsed.apply is False
    assert not hasattr(parsed, "allow_stable")
    verify_parsed = parser.parse_args(["channel", "verify", "--repository", str(repo), "--root", str(staging_pinned)])
    assert verify_parsed.channel == "staging"
    assert not hasattr(verify_parsed, "apply")


@pytest.mark.parametrize("version", ["1.0.0-beta.1", "1.0.0-beta.10", "1.0.0", "2.0.0", "0.1.0-demo.1"])
def test_version_validation_accepts_beta_and_production_shapes(version: str) -> None:
    assert inventory.version_key(version) == version
    assert ch._expect_version(version, "version") == version


@pytest.mark.parametrize(
    "bad",
    [
        "01.0.0",
        "1.00.0",
        "1.0.01",
        "1.0.0-beta.01",
        "18446744073709551616.0.0",
        "1.0.0+build",
        "v1.0.0",
        "1.0.0-beta..1",
    ],
)
def test_version_validation_rejects_non_strict_or_unbounded_forms(bad: str) -> None:
    with pytest.raises(ValueError):
        inventory.version_key(bad)
    with pytest.raises(ch.MetadataError):
        ch._expect_version(bad, "version")



def test_online_profile_publish_and_canonical_artifact_guards(tmp_path: Path) -> None:
    repo, key_paths, _ = init_channel(tmp_path / "publish", tmp_path / "publish-repo")
    output_root = tmp_path / "publish" / "releases"
    zip_path, _ = seed_release(output_root, tmp_path / "publish-builds", VERSION, profile="online")
    assert zip_path.name == f"FactoriX-{VERSION}-linux-amd64-online.zip"
    published = publish_simple(tmp_path / "publish", repo, key_paths, VERSION)
    assert published["status"] == "published"
    artifact_path = ch.artifact_target_path(VERSION, "linux/amd64", zip_path.name)
    stored = repo / "staging" / target_storage_relpath(artifact_path, packaging.digest(zip_path))
    assert stored.is_file()
    assert packaging.digest(stored) == packaging.digest(zip_path)

    # A v2 archive with a legacy filename must fail closed.
    mismatch_root = tmp_path / "mismatch"
    mismatch_releases = mismatch_root / "releases"
    mismatch_zip, _ = seed_release(mismatch_releases, mismatch_root / "builds", VERSION, profile="online")
    legacy_name = f"FactoriX-{VERSION}-linux-amd64-offline.zip"
    mismatch_zip.rename(mismatch_zip.with_name(legacy_name))
    sidecar = mismatch_zip.with_suffix(".zip.sha256")
    new_sidecar = mismatch_zip.with_name(legacy_name + ".sha256")
    sidecar.rename(new_sidecar)
    new_sidecar.write_text(f"{hashlib.sha256(mismatch_zip.with_name(legacy_name).read_bytes()).hexdigest()}  {legacy_name}\n", encoding="ascii")
    with pytest.raises(channel_publish.PublicationError, match="filename does not match its package profile"):
        channel_publish.publish_release(
            mismatch_releases, VERSION, repository=repo, channel="staging",
            signers=load_signers(key_paths), apply=True, now=utc_now(),
        )

    # Two canonical artifact names in one qualified release are ambiguous.
    ambiguous_root = tmp_path / "ambiguous"
    ambiguous_releases = ambiguous_root / "releases"
    ambiguous_zip, _ = seed_release(ambiguous_releases, ambiguous_root / "builds", VERSION, profile="online")
    import shutil as _shutil
    alternate = ambiguous_zip.with_name(legacy_name)
    _shutil.copyfile(ambiguous_zip, alternate)
    alternate.with_suffix(".zip.sha256").write_text(
        f"{hashlib.sha256(alternate.read_bytes()).hexdigest()}  {alternate.name}\n", encoding="ascii"
    )
    with pytest.raises(channel_publish.PublicationError, match="exactly one canonical"):
        channel_publish.publish_release(
            ambiguous_releases, VERSION, repository=repo, channel="staging",
            signers=load_signers(key_paths), apply=True, now=utc_now(),
        )


def test_release_metadata_remote_oci_schema_is_strict_and_channel_scoped() -> None:
    def make(**overrides):
        values = dict(
            version=VERSION,
            source_commit=COMMIT,
            platform="linux/amd64",
            artifact_name=f"FactoriX-{VERSION}-linux-amd64-online.zip",
            artifact_length=123,
            artifact_sha256="a" * 64,
            oci_reference=f"factorix/appliance:{VERSION}",
            oci_manifest_digest="sha256:" + "b" * 64,
            oci_config_identity="sha256:" + "c" * 64,
            minimum_agent="1.0.0",
            minimum_config_schema=1,
            remote_oci=None,
        )
        values.update(overrides)
        return ch.make_release_metadata(**values)

    remote = {
        "repository": ch.REMOTE_REPOSITORY_STAGING,
        "platform": "linux/amd64",
        "manifest_digest": "sha256:" + "d" * 64,
        "config_identity": "sha256:" + "c" * 64,
        "manifest_length": 2048,
    }
    legacy = make()
    assert legacy["schema_version"] == 1 and "remote_oci" not in legacy
    assert ch.validate_release_metadata(legacy, expected_channel="staging") is legacy
    assert ch.validate_release_metadata(legacy, expected_channel="internal") is legacy
    document = make(remote_oci=remote)
    assert document["schema_version"] == 2 and document["remote_oci"] == remote
    validated = ch.validate_release_metadata(document, expected_channel="staging")
    assert validated["remote_oci"] == remote
    internal = make(remote_oci={**remote, "repository": ch.REMOTE_REPOSITORY_INTERNAL})
    assert ch.validate_release_metadata(internal, expected_channel="internal")["remote_oci"]["repository"] == ch.REMOTE_REPOSITORY_INTERNAL
    for bad_channel in ("internal", "stable"):
        with pytest.raises(ch.MetadataError, match="repository does not match channel"):
            ch.validate_release_metadata(document, expected_channel=bad_channel)
    with pytest.raises(ch.MetadataError, match="repository does not match channel"):
        ch.validate_release_metadata(internal, expected_channel="staging")
    with pytest.raises(ch.MetadataError):
        make(remote_oci={**remote, "repository": "ghcr.io/dangtai111325/factorix-appliance/extra"})

    def assert_rejected(mutator, *, channel="staging") -> None:
        candidate = json.loads(json.dumps(document))
        mutator(candidate)
        with pytest.raises(ch.MetadataError):
            ch.validate_release_metadata(candidate, expected_channel=channel)

    repositories = [
        "ghcr.io/other/factorix-appliance", "https://ghcr.io/dangtai111325/factorix-appliance",
        "ghcr.io/dangtai111325/factorix-appliance:latest", "GHCR.IO/dangtai111325/factorix-appliance",
        "user@ghcr.io/dangtai111325/factorix-appliance", "ghcr.io:443/dangtai111325/factorix-appliance",
        "ghcr.io/dangtai111325/factorix-appliance-staging/child", "",
    ]
    for repository in repositories:
        assert_rejected(lambda d, r=repository: d["remote_oci"].__setitem__("repository", r))
    assert_rejected(lambda d: d["remote_oci"].__setitem__("platform", "windows/amd64"))
    assert_rejected(lambda d: d.__setitem__("platform", "windows/amd64"))
    assert_rejected(lambda d: d["remote_oci"].__setitem__("config_identity", "sha256:" + "e" * 64))
    assert_rejected(lambda d: d["oci"].__setitem__("config_identity", "sha256:" + "e" * 64))
    assert_rejected(lambda d: d["artifact"].__setitem__("name", f"FactoriX-{VERSION}-linux-amd64-offline.zip"))
    for length in (0, 4 * 1024 * 1024 + 1, True, False, "2048"):
        assert_rejected(lambda d, value=length: d["remote_oci"].__setitem__("manifest_length", value))
    for digest in ("sha256:" + "D" * 64, "sha256:" + "d" * 63, "d" * 64, "sha256:" + "d" * 64 + "x"):
        assert_rejected(lambda d, value=digest: d["remote_oci"].__setitem__("manifest_digest", value))
    assert_rejected(lambda d: d["remote_oci"].pop("manifest_length"))
    assert_rejected(lambda d: d["remote_oci"].__setitem__("extra", 1))
    assert_rejected(lambda d: d.update({"schema_version": 1, "remote_oci": remote}))
    assert_rejected(lambda d: d.__setitem__("schema_version", 2) if d.pop("remote_oci", None) else None)
    assert_rejected(lambda d: d.__setitem__("schema_version", 3))
    assert_rejected(lambda d: d.__setitem__("unexpected", True))
    assert_rejected(lambda d: d["remote_oci"].__setitem__("repository", ch.REMOTE_REPOSITORY_STAGING), channel="internal")


def test_online_signed_v2_remote_oci_verify_reads_signed_field_without_artifact_download(tmp_path: Path, monkeypatch) -> None:
    import dataclasses

    repo, key_paths, pinned = init_channel(tmp_path, tmp_path / "repo")
    output_root = tmp_path / "releases"
    zip_path, _entry = seed_release(output_root, tmp_path / "builds", VERSION, profile="online")
    original = channel_publish.load_qualified_release

    @dataclasses.dataclass(frozen=True)
    class RemoteQualifiedRelease(channel_publish.QualifiedRelease):
        remote_oci: dict | None = None

        def release_metadata(self) -> dict:
            values = {field.name: getattr(self, field.name) for field in dataclasses.fields(channel_publish.QualifiedRelease)}
            return ch.make_release_metadata(
                version=values["version"], source_commit=values["source_commit"], platform=values["platform"],
                artifact_name=values["artifact_name"], artifact_length=values["length"], artifact_sha256=values["sha256"],
                oci_reference=values["oci_reference"], oci_manifest_digest=values["oci_manifest_digest"],
                oci_config_identity=values["oci_config_identity"], minimum_agent=values["minimum_agent"],
                minimum_config_schema=values["minimum_config_schema"], remote_oci=self.remote_oci,
            )

    def load_remote(output, version, *, platform="linux/amd64"):
        base = original(output, version, platform=platform)
        values = {
            field.name: getattr(base, field.name)
            for field in dataclasses.fields(channel_publish.QualifiedRelease)
            if field.name != "remote_oci"
        }
        return RemoteQualifiedRelease(**values, remote_oci={
            "repository": ch.REMOTE_REPOSITORY_STAGING,
            "platform": "linux/amd64",
            "manifest_digest": "sha256:" + "d" * 64,
            "config_identity": base.oci_config_identity,
            "manifest_length": 2048,
        })

    monkeypatch.setattr(channel_publish, "load_qualified_release", load_remote)
    publish = channel_publish.publish_release(
        output_root, VERSION, repository=repo, channel="staging",
        signers=load_signers(key_paths), apply=True, now=utc_now(),
    )
    assert publish["status"] == "published"
    assert zip_path.stat().st_size > 0
    # inspect_channel verifies TUF metadata and the signed release target without copying the ZIP.
    inspected = channel_client.inspect_channel(repo, "staging", pinned, expected_version=VERSION, expected_platform="linux/amd64")
    assert inspected["verified"] is True and inspected["artifact_verified"] is False
    assert inspected["remote_oci"]["repository"] == ch.REMOTE_REPOSITORY_STAGING
    assert inspected["release"]["schema_version"] == 2
    assert inspected["release"]["remote_oci"] == inspected["remote_oci"]
    assert inspected["release"]["oci"]["config_identity"] == inspected["remote_oci"]["config_identity"]
    # v1 output must retain the legacy top-level shape.
    assert "remote_oci" in inspected and "remote_oci" in inspected["release"]
