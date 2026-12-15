"""Synthetic read-only registry proof and local publisher integration tests."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys

import pytest
from securesystemslib.signer import CryptoSigner

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import channel as ch  # noqa: E402
from tools.release import channel_client, channel_publish, cli, inventory, manifest, packaging, registry_oci  # noqa: E402

VERSION = "1.0.0-beta.1"
VERSION2 = "1.0.0-beta.2"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
SERVICES = ("postgres", "rabbitmq", "tdengine")
NOW = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)


def _config_bytes(version: str = VERSION, commit: str = COMMIT, **overrides) -> bytes:
    document = {
        "architecture": "amd64",
        "os": "linux",
        "config": {"Labels": {
            "com.factorix.product": "FactoriX",
            "org.opencontainers.image.version": version,
            "org.opencontainers.image.revision": commit,
        }},
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "1" * 64]},
    }
    for key, value in overrides.items():
        if "." in key:
            section, field = key.split(".", 1)
            document[section][field] = value
        else:
            document[key] = value
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _manifest_bytes(config: bytes, **overrides) -> bytes:
    config_digest = "sha256:" + hashlib.sha256(config).hexdigest()
    document = {
        "schemaVersion": 2,
        "mediaType": registry_oci.OCI_IMAGE_MANIFEST,
        "config": {
            "mediaType": "application/vnd.oci.image.config.v1+json",
            "digest": config_digest,
            "size": len(config),
        },
        "layers": [{
            "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
            "digest": "sha256:" + "2" * 64,
            "size": 512,
        }],
    }
    for key, value in overrides.items():
        if value is None:
            document.pop(key, None)
        else:
            document[key] = value
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _install_reader(monkeypatch, manifest_raw: bytes, config_raw: bytes, *, calls=None):
    def read_bounded(args: list[str], *, maximum: int, label: str) -> bytes:
        if calls is not None:
            calls.append((list(args), maximum, label))
        if label == "manifest":
            return manifest_raw
        if label == "config blob":
            return config_raw
        raise AssertionError(f"unexpected registry read {label}")

    monkeypatch.setattr(registry_oci, "_read_bounded", read_bounded)


def _proof(monkeypatch, manifest_raw: bytes, config_raw: bytes, *, channel: str = "staging", version: str = VERSION, commit: str = COMMIT):
    _install_reader(monkeypatch, manifest_raw, config_raw)
    return registry_oci.verify_remote_oci(
        channel,
        _digest(manifest_raw),
        version=version,
        source_commit=commit,
        expected_config=_digest(config_raw),
    )


def test_registry_proof_validates_exact_fixed_repository_manifest_and_config(monkeypatch) -> None:
    for channel, expected_repo in (("staging", ch.REMOTE_REPOSITORY_STAGING), ("internal", ch.REMOTE_REPOSITORY_INTERNAL)):
        config = _config_bytes()
        manifest_raw = _manifest_bytes(config)
        calls: list = []
        _install_reader(monkeypatch, manifest_raw, config, calls=calls)
        result = registry_oci.verify_remote_oci(
            channel,
            _digest(manifest_raw),
            version=VERSION,
            source_commit=COMMIT,
            expected_config=_digest(config),
        )
        assert result == {
            "repository": expected_repo,
            "platform": "linux/amd64",
            "manifest_digest": _digest(manifest_raw),
            "config_identity": _digest(config),
            "manifest_length": len(manifest_raw),
        }
        assert calls == [
            (["manifest", "get", f"{expected_repo}@{_digest(manifest_raw)}", "--format", "raw-body"], registry_oci.MAX_MANIFEST_BYTES, "manifest"),
            (["blob", "get", expected_repo, _digest(config)], registry_oci.MAX_CONFIG_BYTES, "config blob"),
        ]

    for channel in ("stable", "other", ""):
        calls = []
        monkeypatch.setattr(registry_oci, "_read_bounded", lambda *a, **k: calls.append(a))
        with pytest.raises(registry_oci.RegistryProofError, match="Unsupported channel"):
            registry_oci.verify_remote_oci(channel, "sha256:" + "a" * 64, version=VERSION, source_commit=COMMIT, expected_config="sha256:" + "b" * 64)
        assert calls == []


def test_registry_proof_rejects_tampering_and_invalid_manifest_shapes(monkeypatch) -> None:
    config = _config_bytes()
    manifest_raw = _manifest_bytes(config)
    calls: list = []
    monkeypatch.setattr(registry_oci, "_read_bounded", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("unexpected read")))
    with pytest.raises(registry_oci.RegistryProofError):
        registry_oci.verify_remote_oci("staging", "not-a-digest", version=VERSION, source_commit=COMMIT, expected_config=_digest(config))
    with pytest.raises(registry_oci.RegistryProofError):
        registry_oci.verify_remote_oci("staging", _digest(manifest_raw), version=VERSION, source_commit=COMMIT, expected_config="bad")
    assert calls == []

    # Re-encoded JSON has a different exact digest and must fail before config fetch.
    reencoded = json.dumps(json.loads(manifest_raw), indent=1).encode()
    calls = []
    _install_reader(monkeypatch, reencoded, config, calls=calls)
    with pytest.raises(registry_oci.RegistryProofError, match="do not match the requested digest"):
        registry_oci.verify_remote_oci("staging", _digest(manifest_raw), version=VERSION, source_commit=COMMIT, expected_config=_digest(config))
    assert len(calls) == 1

    bad_manifests = []
    def mutate(change):
        document = json.loads(manifest_raw)
        change(document)
        bad_manifests.append(json.dumps(document, sort_keys=True, separators=(",", ":")).encode())

    mutate(lambda d: d.__setitem__("schemaVersion", 1))
    mutate(lambda d: d.__setitem__("schemaVersion", True))
    mutate(lambda d: d.__setitem__("mediaType", "application/vnd.oci.image.index.v1+json"))
    mutate(lambda d: d.pop("mediaType"))
    mutate(lambda d: d.pop("layers"))
    mutate(lambda d: d.__setitem__("layers", []))
    mutate(lambda d: d.__setitem__("subject", {"digest": "sha256:" + "3" * 64, "size": 1, "mediaType": "x"}))
    mutate(lambda d: d.__setitem__("manifests", []))
    mutate(lambda d: d.__setitem__("artifactType", "application/x"))
    mutate(lambda d: d.__setitem__("annotations", {"key": 1}))
    mutate(lambda d: d["config"].__setitem__("digest", "sha256:" + "4" * 64))
    mutate(lambda d: d["config"].__setitem__("size", 0))
    mutate(lambda d: d["config"].__setitem__("mediaType", "application/octet-stream"))
    mutate(lambda d: d["config"].__setitem__("urls", ["https://evil.example/config"]))
    mutate(lambda d: d["config"].__setitem__("data", "AAAA"))
    mutate(lambda d: d["config"].pop("size"))
    mutate(lambda d: d["layers"][0].__setitem__("mediaType", "application/vnd.oci.image.layer.nondistributable.v1.tar+gzip"))
    mutate(lambda d: d["layers"][0].__setitem__("digest", "sha256:XYZ"))
    mutate(lambda d: d["layers"][0].pop("size"))
    mutate(lambda d: d["layers"][0].__setitem__("urls", ["https://evil.example/layer"]))
    for raw in bad_manifests:
        calls = []
        _install_reader(monkeypatch, raw, config, calls=calls)
        with pytest.raises(registry_oci.RegistryProofError):
            registry_oci.verify_remote_oci("staging", _digest(raw), version=VERSION, source_commit=COMMIT, expected_config=_digest(config))
        assert len(calls) == 1, "config must not be read when manifest shape is invalid"

    # Oversized raw manifest is rejected before parsing/config read.
    oversized = b" " * (registry_oci.MAX_MANIFEST_BYTES + 1)
    calls = []
    _install_reader(monkeypatch, oversized, config, calls=calls)
    with pytest.raises(registry_oci.RegistryProofError, match="size bound"):
        registry_oci.verify_remote_oci("staging", _digest(oversized), version=VERSION, source_commit=COMMIT, expected_config=_digest(config))
    assert len(calls) == 1


def test_registry_proof_rejects_config_tampering_identity_and_runtime_mismatches(monkeypatch) -> None:
    cases = []
    cases.append(("truncated", _config_bytes()[:-1]))
    cases.append(("wrong_config_digest", _config_bytes("9.9.9", COMMIT)))
    cases.append(("wrong_arch", _config_bytes(architecture="arm64")))
    cases.append(("wrong_os", _config_bytes(os="windows")))
    cases.append(("wrong_version", _config_bytes(version="9.9.9")))
    cases.append(("wrong_commit", _config_bytes(commit="a" * 40)))
    cases.append(("wrong_diff_count", _config_bytes(**{"rootfs.diff_ids": []})))
    cases.append(("bad_diff_digest", _config_bytes(**{"rootfs.diff_ids": ["bad"]})))
    cases.append(("wrong_rootfs_type", _config_bytes(**{"rootfs.type": "other"})))
    cases.append(("missing_labels", _config_bytes(**{"config.Labels": None})))
    cases.append(("wrong_product", _config_bytes(**{"config.Labels": {"com.factorix.product": "Other", "org.opencontainers.image.version": VERSION, "org.opencontainers.image.revision": COMMIT}})))
    cases.append(("malformed_json", b"{"))
    cases.append(("non_object_json", b"[]"))
    for name, config in cases:
        # Keep manifest descriptor digest/size aligned with the tampered config unless testing mismatch.
        manifest_raw = _manifest_bytes(config)
        _install_reader(monkeypatch, manifest_raw, config)
        with pytest.raises(registry_oci.RegistryProofError, match="."):
            registry_oci.verify_remote_oci("staging", _digest(manifest_raw), version=VERSION, source_commit=COMMIT, expected_config=_digest(config))
    # Config size / digest mismatch against the fixed manifest descriptor.
    config = _config_bytes()
    manifest_raw = _manifest_bytes(config)
    for bad_config in (config + b" ", b"{}"):
        _install_reader(monkeypatch, manifest_raw, bad_config)
        with pytest.raises(registry_oci.RegistryProofError):
            registry_oci.verify_remote_oci("staging", _digest(manifest_raw), version=VERSION, source_commit=COMMIT, expected_config=_digest(config))


def test_bounded_regctl_reader_requires_client_and_enforces_size_and_timeout(monkeypatch) -> None:
    monkeypatch.setattr(registry_oci.shutil, "which", lambda _name: None)
    with pytest.raises(registry_oci.RegistryProofError, match="regctl"):
        registry_oci._read_bounded(["manifest", "get", "ghcr.io/x/y:z"], maximum=4, label="manifest")

    class FakeProcess:
        def __init__(self, data: bytes):
            self.stdout = io.BytesIO(data)
            self.killed = False
            self.returncode = None
        def wait(self, timeout=None):
            if self.killed:
                self.returncode = -9
            return 0 if self.returncode is None else self.returncode
        def poll(self):
            return self.returncode
        def kill(self):
            self.killed = True

    calls = []
    def fake_popen(args, **kwargs):
        calls.append((list(args), kwargs))
        return FakeProcess(b"12345")
    monkeypatch.setattr(registry_oci.shutil, "which", lambda _name: "/usr/local/bin/regctl")
    monkeypatch.setattr(registry_oci.subprocess, "Popen", fake_popen)
    with pytest.raises(registry_oci.RegistryProofError, match="size bound"):
        registry_oci._read_bounded(["manifest", "get", "ghcr.io/x/y@sha256:" + "a" * 64, "--format", "raw-body"], maximum=4, label="manifest")
    assert calls and calls[0][0][0] == "/usr/local/bin/regctl"
    assert calls[0][1]["shell"] is False if "shell" in calls[0][1] else True
    assert calls[0][1]["stderr"] is registry_oci.subprocess.DEVNULL
    assert calls[0][1]["stdin"] is registry_oci.subprocess.DEVNULL


def _make_online_release(output_root: Path, build_root: Path, version: str, config: bytes, *, state: str = "qualified", qualification: dict | None = None, profile: str = "online", source_commit: str = COMMIT) -> tuple[Path, str]:
    release_dir = output_root / "qualified" / version
    release_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    bundle = build_root / version / f"FactoriX-{version}"
    bundle.mkdir(parents=True, exist_ok=True)
    files = {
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
    for rel, data in files.items():
        path = bundle / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    app_config = _digest(config)
    images = {
        "app": {
            "alias": f"factorix/appliance:{version}",
            "image_id": app_config,
            "manifest_digest": "sha256:" + hashlib.sha256(f"archive-{version}".encode()).hexdigest(),
        }
    }
    images.update({service: {
        "alias": f"factorix-deps/{service}:{version}",
        "image_id": "sha256:" + hashlib.sha256(service.encode()).hexdigest(),
        "manifest_digest": "sha256:" + hashlib.sha256(f"{service}-{version}".encode()).hexdigest(),
    } for service in SERVICES})
    meta = manifest.make_manifest(ROOT, version, source_commit, images, packaging=profile)
    manifest.dump(bundle / "release/manifest.json", meta)
    lines = sorted(
        f"{packaging.digest(path)}  {path.relative_to(bundle).as_posix()}\n"
        for path in bundle.rglob("*") if path.is_file()
    )
    (bundle / packaging.CHECKSUMS).write_text("".join(lines), encoding="utf-8")
    artifact_name = f"FactoriX-{version}-linux-amd64-{profile}.zip"
    zip_path = release_dir / artifact_name
    packaging.make_zip(bundle, zip_path)
    digest = packaging.digest(zip_path)
    zip_path.with_suffix(".zip.sha256").write_text(f"{digest}  {artifact_name}\n", encoding="ascii")
    entry = {
        "state": state,
        "source_commit": source_commit,
        "sha256": digest,
        "pinned": False,
        "distributed": False,
        "started_at": "2026-12-15T00:00:00+00:00",
        "compatibility": {"minimum_agent": "1.0.0", "minimum_config_schema": 1},
    }
    if state == "qualified":
        entry["qualified_at"] = "2026-12-15T00:00:00+00:00"
        entry["platform_qualification"] = qualification or {"linux": "PASS", "windows": "PASS"}
    index = inventory.read_index(output_root) if (output_root / "release-index.json").exists() else {"schema_version": 1, "releases": {}}
    index["releases"][version] = entry
    inventory.write_index(output_root, index)
    return zip_path, app_config


def _init_channel(tmp_path: Path, repo: Path, channel: str = "staging"):
    key_paths = {}
    key_dir = tmp_path / "keys" / channel
    key_dir.mkdir(parents=True, exist_ok=True)
    for role in ch.ROLES:
        signer = CryptoSigner.generate_ed25519()
        path = key_dir / f"{role}.pem"
        path.write_bytes(signer.private_bytes)
        path.chmod(0o600)
        key_paths[role] = path
    signers = {role: [ch.load_signer(path)] for role, path in key_paths.items()}
    result = ch.initialize_repository(repo, channel, role_signers=signers, apply=True, now=NOW)
    assert result["status"] == "initialized"
    pinned = tmp_path / "pinned" / f"{channel}-root.json"
    pinned.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(repo / channel / "metadata" / "1.root.json", pinned)
    pinned.chmod(0o600)
    return key_paths, pinned


def _tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()}


def _signers(key_paths: dict[str, Path]):
    return {role: [ch.load_signer(path)] for role, path in key_paths.items() if role != "root"}


def test_publisher_opt_in_remote_oci_dry_run_apply_signed_read_and_guards(tmp_path: Path, monkeypatch, capsys) -> None:
    config = _config_bytes()
    manifest_raw = _manifest_bytes(config)
    manifest_digest = _digest(manifest_raw)
    output_root = tmp_path / "releases"
    _make_online_release(output_root, tmp_path / "builds", VERSION, config)
    repo = tmp_path / "repo"
    key_paths, pinned = _init_channel(tmp_path, repo)

    calls: list = []
    _install_reader(monkeypatch, manifest_raw, config, calls=calls)
    before_repo, before_index = _tree(repo), (output_root / "release-index.json").read_bytes()
    planned = channel_publish.publish_release(
        output_root, VERSION, repository=repo, channel="staging", apply=False, now=NOW, oci_manifest_digest=manifest_digest
    )
    assert planned["status"] == "planned" and planned["dry_run"] is True
    assert planned["remote_oci"]["repository"] == ch.REMOTE_REPOSITORY_STAGING
    assert planned["remote_oci"]["manifest_digest"] == manifest_digest
    assert planned["oci"]["config_identity"] == planned["remote_oci"]["config_identity"]
    assert calls and calls[0][0] == ["manifest", "get", f"{ch.REMOTE_REPOSITORY_STAGING}@{manifest_digest}", "--format", "raw-body"]
    assert _tree(repo) == before_repo and (output_root / "release-index.json").read_bytes() == before_index

    calls.clear()
    published = channel_publish.publish_release(
        output_root, VERSION, repository=repo, channel="staging", signers=_signers(key_paths),
        apply=True, now=NOW, oci_manifest_digest=manifest_digest,
    )
    assert published["status"] == "published" and published["remote_oci"] == planned["remote_oci"]
    inspected = channel_client.inspect_channel(repo, "staging", pinned, expected_version=VERSION, expected_platform="linux/amd64")
    assert inspected["verified"] is True and inspected["artifact_verified"] is False
    assert inspected["release"]["schema_version"] == 2
    assert inspected["release"]["remote_oci"] == published["remote_oci"]
    assert inspected["remote_oci"] == published["remote_oci"]

    # Re-publishing the same verified metadata is idempotent only with matching release metadata hash.
    again = channel_publish.publish_release(
        output_root, VERSION, repository=repo, channel="staging", signers=_signers(key_paths),
        apply=True, now=NOW, oci_manifest_digest=manifest_digest,
    )
    assert again["status"] == "unchanged"

    # A different verified manifest for the same version cannot silently change its immutable signed release.
    config2 = _config_bytes()
    manifest2_raw = _manifest_bytes(config2, annotations={"variant": "different"})
    _install_reader(monkeypatch, manifest2_raw, config2)
    with pytest.raises(channel_publish.PublicationError, match="different immutable target"):
        channel_publish.publish_release(
            output_root, VERSION, repository=repo, channel="staging", signers=_signers(key_paths),
            apply=True, now=NOW, oci_manifest_digest=_digest(manifest2_raw),
        )

    # A failure in registry proof leaves local repository/index untouched and supports another identity namespace.
    _install_reader(monkeypatch, manifest_raw, _config_bytes(version="9.9.9"))
    with pytest.raises(channel_publish.PublicationError, match="Remote OCI proof failed"):
        channel_publish.publish_release(
            output_root, VERSION, repository=repo, channel="staging", apply=False, now=NOW, oci_manifest_digest=manifest_digest,
        )

    # Active v2 channel cannot regress a newer version to legacy schema 1 without proof.
    _make_online_release(output_root, tmp_path / "builds", VERSION2, _config_bytes(version=VERSION2))
    with pytest.raises(channel_publish.PublicationError, match="active release uses verified remote OCI metadata"):
        channel_publish.publish_release(
            output_root, VERSION2, repository=repo, channel="staging", signers=_signers(key_paths),
            apply=True, now=NOW,
        )

    # Remote source release cannot be promoted across namespace; it must be independently verified on target channel.
    with pytest.raises(channel_publish.PublicationError, match="publish this version independently"):
        channel_publish.promote_release(
            output_root, VERSION, repository=repo, from_channel="staging", to_channel="internal",
            signers=_signers(key_paths), apply=False, now=NOW,
        )

    # CLI accepts the explicit proof flag for publish; withdraw does not expose it.
    parsed = cli.parser().parse_args(["publish", "--version", VERSION, "--oci-manifest-digest", manifest_digest])
    assert parsed.oci_manifest_digest == manifest_digest
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["withdraw", "--version", VERSION, "--oci-manifest-digest", manifest_digest])

    # Internal channel uses its own fixed GHCR repository, with an independent local repository namespace.
    internal_repo = tmp_path / "internal-repo"
    internal_keys, _ = _init_channel(tmp_path / "internal", internal_repo, channel="internal")
    _install_reader(monkeypatch, manifest_raw, config)
    internal = channel_publish.publish_release(
        output_root, VERSION, repository=internal_repo, channel="internal", signers=_signers(internal_keys),
        apply=True, now=NOW, oci_manifest_digest=manifest_digest,
    )
    assert internal["remote_oci"]["repository"] == ch.REMOTE_REPOSITORY_INTERNAL


def test_publisher_legacy_and_preproof_rejections_never_read_registry(tmp_path: Path, monkeypatch) -> None:
    config = _config_bytes()
    manifest_raw = _manifest_bytes(config)
    manifest_digest = _digest(manifest_raw)
    monkeypatch.setattr(registry_oci, "_read_bounded", lambda *a, **k: (_ for _ in ()).throw(AssertionError("registry proof must not run")))
    output_root = tmp_path / "releases"
    _make_online_release(output_root, tmp_path / "builds", VERSION, config)
    repo = tmp_path / "repo"
    key_paths, _ = _init_channel(tmp_path, repo)
    legacy = channel_publish.publish_release(output_root, VERSION, repository=repo, channel="staging", signers=_signers(key_paths), apply=True, now=NOW)
    assert legacy["remote_oci"] is None

    # Candidate/Windows-unqualified releases fail before reading registry proof.
    for version, kwargs in (
        (VERSION2, {"state": "candidate"}),
        ("1.0.0-beta.3", {"qualification": {"linux": "PASS", "windows": "NOT_RUN"}}),
    ):
        _make_online_release(output_root, tmp_path / "builds", version, _config_bytes(version=version), **kwargs)
        with pytest.raises(channel_publish.QualificationError):
            channel_publish.publish_release(
                output_root, version, repository=repo, channel="staging", apply=False, now=NOW, oci_manifest_digest=manifest_digest,
            )

    # Offline artifact refuses registry opt-in before any external read.
    offline_root = tmp_path / "offline-releases"
    _make_online_release(offline_root, tmp_path / "offline-builds", VERSION, config, profile="offline")
    with pytest.raises(channel_publish.PublicationError, match="online-dependency artifact"):
        channel_publish.publish_release(
            offline_root, VERSION, repository=repo, channel="staging", apply=False, now=NOW, oci_manifest_digest=manifest_digest,
        )
    # Stable channel is denied before any external read.
    with pytest.raises(channel_publish.PolicyError, match="Stable"):
        channel_publish.publish_release(
            output_root, VERSION, repository=repo, channel="stable", apply=False, now=NOW, oci_manifest_digest=manifest_digest,
        )
