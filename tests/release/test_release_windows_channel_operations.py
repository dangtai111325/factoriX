"""Native Windows CLI publish/export/refresh integration with synthetic fixtures."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

tuf = pytest.importorskip("tuf.api.metadata")
crypto = pytest.importorskip("securesystemslib.signer")

from tools.release import channel as ch  # noqa: E402
from tools.release import channel_client, channel_keys, channel_publish, cli, inventory, manifest, packaging, registry_oci, windows_channel_store, windows_key_acl  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Native Windows NTFS channel publish/export/refresh requires Windows"
)

VERSION = "1.0.0-demo.1"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "d" * 64


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def private_dir(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    windows_channel_store.create_owner_only_directory(path.resolve())
    return path.resolve()


def run_cli(capsys, argv: list[str]):
    capsys.readouterr()
    code = cli.main(argv)
    out, err = capsys.readouterr()
    value = json.loads(out) if code == 0 and out.strip() else None
    return code, value, err


def make_keys(base: Path) -> dict[str, Path]:
    key_dir = private_dir(base / "keys")
    paths = {}
    for role in ch.ROLES:
        result = channel_keys.generate_role_key(role, key_dir)
        assert result["status"] == "generated"
        paths[role] = key_dir / f"{role}.pem"
    return paths


def init_channel(capsys, repo: Path, keys: dict[str, Path], channel: str = "staging", now: datetime | None = None):
    now_text = ch.format_utc(now or utc_now())
    args = [
        "channel", "init", "--repository", str(repo), "--channel", channel,
        "--root-key", str(keys["root"]), "--targets-key", str(keys["targets"]),
        "--snapshot-key", str(keys["snapshot"]), "--timestamp-key", str(keys["timestamp"]),
        "--apply", "--now", now_text,
    ]
    code, value, err = run_cli(capsys, args)
    assert code == 0, err
    assert value["status"] == "initialized"
    return value


def build_qualified_online_release(
    output_root: Path,
    build_root: Path,
    *,
    version: str = VERSION,
    qualification: dict | None = None,
    profile: str = "online",
) -> tuple[Path, dict]:
    release_dir = output_root / "qualified" / version
    release_dir.mkdir(parents=True, exist_ok=True)
    bundle = build_root / version / f"FactoriX-{version}"
    bundle.mkdir(parents=True, exist_ok=True)
    files = {
        rel: (b"fixture payload\n" if rel not in {"release/manifest.json", packaging.CHECKSUMS} else b"")
        for rel in packaging.REQUIRED
    }
    for rel, data in files.items():
        if not data:
            continue
        path = bundle / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    app_config = "sha256:" + hashlib.sha256(f"config-{version}".encode()).hexdigest()
    images = {
        "app": {
            "alias": f"factorix/appliance:{version}",
            "image_id": app_config,
            "manifest_digest": "sha256:" + hashlib.sha256(f"manifest-{version}".encode()).hexdigest(),
        }
    }
    for service in ("postgres", "rabbitmq", "tdengine"):
        images[service] = {
            "alias": f"factorix-deps/{service}:{version}",
            "image_id": "sha256:" + hashlib.sha256(f"{service}-config-{version}".encode()).hexdigest(),
            "manifest_digest": "sha256:" + hashlib.sha256(f"{service}-manifest-{version}".encode()).hexdigest(),
        }
    meta = manifest.make_manifest(ROOT, version, COMMIT, images, packaging=profile)
    manifest.dump(bundle / "release/manifest.json", meta)
    lines = sorted(
        f"{packaging.digest(path)}  {path.relative_to(bundle).as_posix()}\n"
        for path in bundle.rglob("*")
        if path.is_file() and path.name != Path(packaging.CHECKSUMS).name
    )
    (bundle / packaging.CHECKSUMS).write_text("".join(lines), encoding="utf-8")
    artifact_name = f"FactoriX-{version}-linux-amd64-{profile}.zip"
    zip_path = release_dir / artifact_name
    packaging.make_zip(bundle, zip_path)
    digest = packaging.digest(zip_path)
    zip_path.with_suffix(".zip.sha256").write_text(f"{digest}  {artifact_name}\n", encoding="ascii")
    entry = {
        "state": "qualified",
        "source_commit": COMMIT,
        "sha256": digest,
        "pinned": False,
        "started_at": "2026-12-16T00:00:00+00:00",
        "qualified_at": "2026-12-16T00:00:00+00:00",
        "compatibility": {"minimum_agent": "1.0.0", "minimum_config_schema": 1},
        "platform_qualification": qualification or {"linux": "PASS", "windows": "PASS"},
        "distributed": False,
        "active_channels": [],
    }
    index = inventory.read_index(output_root) if (output_root / "release-index.json").exists() else {"schema_version": 1, "releases": {}}
    index["releases"][version] = entry
    inventory.write_index(output_root, index)
    return zip_path, meta


def fake_remote_oci(channel: str):
    def verify(channel_arg, digest, *, version, source_commit, expected_config):
        assert channel_arg == channel
        assert digest == DIGEST
        return {
            "repository": ch.REMOTE_REPOSITORY_BY_CHANNEL[channel],
            "platform": "linux/amd64",
            "manifest_digest": digest,
            "config_identity": expected_config,
            "manifest_length": 2048,
        }

    return verify


def publish_args(output_root: Path, repo: Path, keys: dict[str, Path], *, channel: str = "staging", now: str, extra=()):
    args = [
        "--output-root", str(output_root), "publish", "--version", VERSION,
        "--channel", channel, "--platform", "linux/amd64", "--repository", str(repo),
        "--oci-manifest-digest", DIGEST, "--apply", "--now", now,
    ]
    args.extend(extra)
    args.extend([
        "--targets-key", str(keys["targets"]),
        "--snapshot-key", str(keys["snapshot"]),
        "--timestamp-key", str(keys["timestamp"]),
    ])
    return args


def test_windows_cli_publish_export_refresh_and_owner_only_tree(tmp_path: Path, monkeypatch, capsys) -> None:
    base = tmp_path.resolve()
    repo = base / "repo"
    windows_channel_store.create_owner_only_directory(repo)
    keys = make_keys(base)
    now = utc_now()
    init_channel(capsys, repo, keys, "staging", now=now)
    output_root = base / "releases"
    build_root = base / "builds"
    zip_path, meta = build_qualified_online_release(output_root, build_root)
    assert meta["alembic_head"]
    monkeypatch.setattr(registry_oci, "verify_remote_oci", fake_remote_oci("staging"))

    # Dry-run publish does not write repository or index.
    before_meta = {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    before_index = (output_root / "release-index.json").read_bytes()
    dry_code, dry, dry_err = run_cli(capsys, [
        "--output-root", str(output_root), "publish", "--version", VERSION,
        "--channel", "staging", "--repository", str(repo), "--oci-manifest-digest", DIGEST,
        "--now", ch.format_utc(now),
    ])
    assert dry_code == 0, dry_err
    assert dry["status"] == "planned" and dry["dry_run"] is True
    assert {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before_meta
    assert (output_root / "release-index.json").read_bytes() == before_index

    code, published, err = run_cli(capsys, publish_args(output_root, repo, keys, now=ch.format_utc(now)))
    assert code == 0, err
    assert published["status"] == "published"
    contract = published["app_contract"]
    assert contract["alembic_head"] == meta["alembic_head"]
    assert set(contract["dependencies"]) == {"postgres", "rabbitmq", "tdengine"}
    assert contract["dependencies"]["postgres"]["alias"] == meta["images"]["postgres"]["alias"]
    assert contract["release_notes"] == "fixture payload\n"
    assert (published["targets_version"], published["snapshot_version"], published["timestamp_version"]) == (2, 2, 2)

    # Native repository metadata/target files carry the protected owner-only ACL.
    channel_dir = repo / "staging"
    windows_key_acl._check_acl(channel_dir, "directory")
    windows_key_acl._check_acl(channel_dir / "metadata", "directory")
    windows_key_acl.read_owner_only_key(channel_dir / "metadata" / "timestamp.json", ch.MAX_METADATA_BYTES)
    windows_key_acl._check_acl(channel_dir / "targets", "directory")
    assert any((channel_dir / "targets").rglob("*.current.json"))

    pinned = base / "public-root.json"
    shutil.copyfile(channel_dir / "metadata" / "root.json", pinned)
    inspected = channel_client.inspect_channel(repo, "staging", pinned, expected_version=VERSION, expected_platform="linux/amd64")
    assert inspected["verified"] is True
    assert inspected["release"]["app_contract"] == contract
    assert inspected["artifact_verified"] is False

    export_out = base / "exported-site"
    export_code, exported, export_err = run_cli(capsys, [
        "channel", "export-pages", "--repository", str(repo), "--root", str(pinned),
        "--channel", "staging", "--output", str(export_out),
    ])
    assert export_code == 0, export_err
    assert exported["status"] == "exported" and exported["artifact_copied"] is False
    exported_files = {p.relative_to(export_out).as_posix() for p in export_out.rglob("*") if p.is_file()}
    assert exported_files == {item["path"] for item in exported["files"]}
    assert not any(name.endswith((".zip", ".sha256", ".pem")) for name in exported_files)
    assert any(name.endswith("metadata/timestamp.json") for name in exported_files)
    assert any(name.endswith("package-provenance.json") for name in exported_files)
    windows_key_acl._check_acl(export_out / "ota", "directory")
    windows_key_acl._check_acl(export_out / "ota" / "staging", "directory")
    windows_key_acl.read_owner_only_key(export_out / "ota" / "staging" / "metadata" / "timestamp.json", ch.MAX_METADATA_BYTES)
    exported_inspected = channel_client.inspect_channel(export_out / "ota", "staging", pinned, expected_version=VERSION, expected_platform="linux/amd64")
    assert exported_inspected["verified"] is True
    assert exported_inspected["release"]["app_contract"] == contract

    # Refresh targets+snapshot+timestamp with explicit TTLs on Windows CLI.
    now2 = now + timedelta(minutes=1)
    refresh_code, refreshed, refresh_err = run_cli(capsys, [
        "channel", "refresh", "--repository", str(repo), "--channel", "staging",
        "--targets-key", str(keys["targets"]), "--snapshot-key", str(keys["snapshot"]),
        "--timestamp-key", str(keys["timestamp"]), "--role", "targets", "--apply",
        "--now", ch.format_utc(now2),
        "--targets-ttl-seconds", "300", "--snapshot-ttl-seconds", "600", "--timestamp-ttl-seconds", "120",
    ])
    assert refresh_code == 0, refresh_err
    assert refreshed["status"] == "refreshed"
    assert refreshed["roles"] == ["targets", "snapshot", "timestamp"]
    assert refreshed["metadata_versions"] == {"root": 1, "targets": 3, "snapshot": 3, "timestamp": 3}
    assert refreshed["expiries"] == {
        "root": ch.format_utc(now + timedelta(days=365)),
        "targets": ch.format_utc(now2 + timedelta(seconds=300)),
        "snapshot": ch.format_utc(now2 + timedelta(seconds=600)),
        "timestamp": ch.format_utc(now2 + timedelta(seconds=120)),
    }
    timestamp_md = ch.Metadata.from_bytes((channel_dir / "metadata" / "timestamp.json").read_bytes())
    assert timestamp_md.signed.version == 3
    assert timestamp_md.signed.expires == now2 + timedelta(seconds=120)
    assert timestamp_md.signed.snapshot_meta.version == 3
    target_md = ch.Metadata.from_bytes((channel_dir / "metadata" / "3.targets.json").read_bytes())
    assert set(str(name) for name in target_md.signed.targets) == {
        ch.pointer_target_path("staging"),
        ch.release_target_path(VERSION, "linux/amd64"),
        ch.package_provenance_target_path(VERSION, "linux/amd64"),
        ch.artifact_target_path(VERSION, "linux/amd64", zip_path.name),
    }
    post_refresh = channel_client.inspect_channel(repo, "staging", pinned, expected_version=VERSION, expected_platform="linux/amd64")
    assert post_refresh["release"]["app_contract"] == contract
    assert post_refresh["metadata_versions"]["targets"] == 3


def test_windows_staging_upgrade_only_flag_is_explicit_staging_only_schema2(tmp_path: Path, monkeypatch, capsys) -> None:
    base = tmp_path.resolve()
    repo = base / "repo"
    windows_channel_store.create_owner_only_directory(repo)
    keys = make_keys(base)
    now = utc_now()
    init_channel(capsys, repo, keys, "staging", now=now)
    output_root = base / "releases"
    build_root = base / "builds"
    build_qualified_online_release(
        output_root, build_root, qualification={"linux": "PASS", "windows": "NOT_RUN"}
    )
    monkeypatch.setattr(registry_oci, "verify_remote_oci", fake_remote_oci("staging"))

    # Normal publish still requires Windows PASS and leaves repository untouched.
    before = {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    code, _, err = run_cli(capsys, publish_args(output_root, repo, keys, now=ch.format_utc(now)))
    assert code == 1 and "windows/amd64" in err
    assert {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before

    # Opt-in staging-only is refused for internal before writes.
    code, _, err = run_cli(capsys, publish_args(output_root, repo, keys, channel="internal", now=ch.format_utc(now), extra=["--staging-upgrade-only"]))
    assert code == 1 and "private staging" in err
    assert not (repo / "internal").exists()

    # Explicit flag requires schema 2 remote OCI data.
    code, _, err = run_cli(capsys, [
        "--output-root", str(output_root), "publish", "--version", VERSION,
        "--channel", "staging", "--repository", str(repo), "--staging-upgrade-only",
        "--apply", "--now", ch.format_utc(now),
        "--targets-key", str(keys["targets"]), "--snapshot-key", str(keys["snapshot"]),
        "--timestamp-key", str(keys["timestamp"]),
    ])
    assert code == 1 and "schema 2" in err

    code, published, err = run_cli(capsys, publish_args(
        output_root, repo, keys, now=ch.format_utc(now), extra=["--staging-upgrade-only"]
    ))
    assert code == 0, err
    assert published["status"] == "published"
    assert published["staging_upgrade_only"] is True
    assert published["windows_qualification"] == "NOT_RUN"
    assert published["qualification"] == {"linux/amd64": "PASS", "windows/amd64": "NOT_RUN"}
    entry = inventory.read_index(output_root)["releases"][VERSION]
    assert entry["platform_qualification"]["windows"] == "NOT_RUN"

    # Windows FAIL cannot be overridden.
    index = inventory.read_index(output_root)
    index["releases"][VERSION]["platform_qualification"]["windows"] = "FAIL"
    inventory.write_index(output_root, index)
    code, _, err = run_cli(capsys, publish_args(
        output_root, repo, keys, now=ch.format_utc(now), extra=["--staging-upgrade-only"]
    ))
    assert code == 1 and "Windows qualification" in err
