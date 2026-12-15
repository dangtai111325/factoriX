"""G4 release-tooling slice: signed static channel metadata and staging publication.

All tests stay offline: they use temporary local directories and an injected
pluggable LocalFileTransport. They never contact a registry or remote network.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import zipfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import channel as cm  # noqa: E402
from tools.release import channel_publish, cli, inventory, manifest, packaging, retention  # noqa: E402
from tools.release.channel_store import CasConflict, ImmutableConflict, LocalFileTransport  # noqa: E402

VERSION = "1.0.0-beta.1"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
SERVICES = ("postgres", "rabbitmq", "tdengine")


def keypair() -> tuple[Ed25519PrivateKey, str]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    return private, public


def keyring(*entries: tuple[str, str, str]) -> cm.Keyring:
    return cm.Keyring.from_keys(
        {key_id: {"public_key": public, "status": status} for key_id, public, status in entries}
    )


def write_keyring_file(path: Path, *entries: tuple[str, str, str]) -> None:
    data = {
        "schema_version": 1,
        "keys": {key_id: {"public_key": public, "status": status} for key_id, public, status in entries},
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def write_private_key_file(path: Path, private: Ed25519PrivateKey) -> None:
    raw = private.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    path.write_bytes(raw)
    path.chmod(0o600)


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
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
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
    meta = manifest.make_manifest(ROOT, version, source_commit, images)
    manifest.dump(bundle_root / "release/manifest.json", meta)
    lines = sorted(
        f"{packaging.digest(path)}  {path.relative_to(bundle_root).as_posix()}\n"
        for path in bundle_root.rglob("*")
        if path.is_file()
    )
    (bundle_root / packaging.CHECKSUMS).write_text("".join(lines), encoding="utf-8")
    zip_name = f"FactoriX-{version}-linux-amd64-offline.zip"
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


def make_release_payload(**overrides) -> dict:
    values = dict(
        version=VERSION,
        channel="staging",
        sequence=1,
        source_commit=COMMIT,
        platform="linux/amd64",
        artifact_name=f"FactoriX-{VERSION}-linux-amd64-offline.zip",
        artifact_length=123,
        artifact_sha256="a" * 64,
        oci_reference=f"factorix/appliance:{VERSION}",
        oci_digest="sha256:" + "b" * 64,
        minimum_agent="1.0.0",
        minimum_config_schema=1,
        issued_at=NOW,
        expires_at=NOW + timedelta(days=30),
        key_policy=cm.make_key_policy(),
    )
    values.update(overrides)
    return cm.make_release_payload(**values)


class RecordingTransport:
    def __init__(self, inner: LocalFileTransport):
        self.inner = inner
        self.events: list[tuple] = []

    def ensure_layout(self) -> None:
        self.events.append(("ensure_layout",))
        self.inner.ensure_layout()

    def put_immutable(self, key: str, data: bytes) -> str:
        self.events.append(("put_immutable", key))
        return self.inner.put_immutable(key, data)

    def get_immutable(self, key: str) -> bytes | None:
        return self.inner.get_immutable(key)

    def read_pointer(self, channel: str):
        return self.inner.read_pointer(channel)

    def cas_pointer(self, channel: str, expected_revision: str | None, data: bytes) -> str:
        self.events.append(("cas_pointer", channel, expected_revision))
        return self.inner.cas_pointer(channel, expected_revision, data)


class FailCasOnceTransport(RecordingTransport):
    def __init__(self, inner: LocalFileTransport):
        super().__init__(inner)
        self.fail_next = True

    def cas_pointer(self, channel: str, expected_revision: str | None, data: bytes) -> str:
        if self.fail_next:
            self.fail_next = False
            self.events.append(("cas_pointer_failed", channel, expected_revision))
            raise CasConflict("simulated pointer CAS failure")
        return super().cas_pointer(channel, expected_revision, data)


def publish_fixture(tmp_path: Path) -> tuple[Path, Path, cm.Keyring, Ed25519PrivateKey, str]:
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds")
    private, public = keypair()
    kr = keyring(("release-1", public, "active"))
    repo = tmp_path / "repo"
    return output_root, repo, kr, private, "release-1"


def test_signed_publish_layout_and_roundtrip(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    result = channel_publish.publish_release(
        output_root,
        VERSION,
        transport=transport,
        keyring=kr,
        signing_key=private,
        key_id=key_id,
        apply=True,
        now=NOW,
    )
    assert result["status"] == "published"
    assert result["channel"] == "staging"
    assert result["sequence"] == 1
    assert result["dry_run"] is False
    state = transport.read_pointer("staging")
    assert state is not None
    channel_doc = cm.verify_signed_document(
        state.data,
        keyring=kr,
        now=NOW,
        expected_kind="channel",
        expected_channel="staging",
        expected_version=VERSION,
        expected_platform="linux/amd64",
        expected_artifact_sha256=result["artifact"]["sha256"],
    )
    release_raw = transport.get_immutable(
        channel_publish._release_metadata_key(channel_doc.payload["release_metadata_sha256"])
    )
    assert release_raw is not None
    verified_channel, release_doc = cm.verify_release_pair(state.data, release_raw, keyring=kr, now=NOW)
    assert release_doc is not None
    payload = verified_channel.payload
    assert payload["product"] == "factorix"
    assert payload["version"] == VERSION
    assert payload["channel"] == "staging"
    assert payload["sequence"] == 1
    assert payload["source_commit"] == COMMIT
    assert payload["platform"] == "linux/amd64"
    assert payload["artifact"] == result["artifact"]
    assert payload["oci"] == result["oci"]
    assert payload["compatibility"] == {"minimum_agent": "1.0.0", "minimum_config_schema": 1}
    assert cm.parse_utc_timestamp(payload["expires_at"]) > cm.parse_utc_timestamp(payload["issued_at"])
    assert payload["release_metadata_sha256"] == hashlib.sha256(release_raw).hexdigest()
    artifact_raw = transport.get_immutable(channel_publish._artifact_key(result["artifact"]["sha256"]))
    assert artifact_raw is not None
    assert cm.verify_artifact_bytes(artifact_raw, release_doc.payload) == result["artifact"]["sha256"]
    assert repo.stat().st_mode & 0o077 == 0
    assert (repo / "artifacts" / "sha256" / result["artifact"]["sha256"]).stat().st_mode & 0o077 == 0
    assert (repo / "channels" / "staging").stat().st_mode & 0o077 == 0


def test_signature_tamper_wrong_key_and_unsigned_fallback_are_rejected(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    raw = transport.read_pointer("staging").data
    tampered = raw.replace(VERSION.encode("utf-8"), b"1.0.0-beta.2")
    assert tampered != raw
    with pytest.raises(cm.SignatureError, match="signature"):
        cm.verify_signed_document(tampered, keyring=kr, now=NOW, expected_kind="channel")
    with pytest.raises(cm.MetadataError, match="canonical"):
        cm.verify_signed_document(raw + b"\n", keyring=kr, now=NOW, expected_kind="channel")
    _, other_public = keypair()
    wrong_same_id = keyring(("release-1", other_public, "active"))
    with pytest.raises(cm.SignatureError, match="signature"):
        cm.verify_signed_document(raw, keyring=wrong_same_id, now=NOW, expected_kind="channel")
    unknown_id = keyring(("other-key", other_public, "active"))
    with pytest.raises(cm.SignatureError, match="untrusted"):
        cm.verify_signed_document(raw, keyring=unknown_id, now=NOW, expected_kind="channel")
    envelope = json.loads(raw)
    unsigned_payload = cm.canonical_json_bytes(envelope["payload"])
    with pytest.raises(cm.MetadataError, match="unexpected fields"):
        cm.verify_signed_document(unsigned_payload, keyring=kr, now=NOW, expected_kind="channel")
    envelope["signature"]["algorithm"] = "rsa"
    with pytest.raises(cm.SignatureError, match="Unsupported signature algorithm"):
        cm.verify_signed_document(cm.canonical_json_bytes(envelope), keyring=kr, now=NOW, expected_kind="channel")


def test_expired_metadata_and_invalid_validity_window_are_rejected(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    raw = transport.read_pointer("staging").data
    with pytest.raises(cm.MetadataError, match="expired"):
        cm.verify_signed_document(raw, keyring=kr, now=NOW + timedelta(days=15), expected_kind="channel")
    envelope = json.loads(raw)
    release_raw = transport.get_immutable(
        channel_publish._release_metadata_key(envelope["payload"]["release_metadata_sha256"])
    )
    assert release_raw is not None
    with pytest.raises(cm.MetadataError, match="expired"):
        cm.verify_signed_document(release_raw, keyring=kr, now=NOW + timedelta(days=31), expected_kind="release")
    overlong = None
    with pytest.raises(cm.MetadataError, match="validity window"):
        overlong = make_release_payload(expires_at=NOW + timedelta(days=500))
    assert overlong is None


def test_duplicate_keys_malformed_json_and_schema_bounds_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(cm.MetadataError, match="Duplicate JSON key"):
        cm.parse_json_strict(b'{"schema_version":1,"schema_version":1}')
    with pytest.raises(cm.MetadataError, match="Duplicate JSON key"):
        cm.verify_signed_document(
            b'{"schema_version":1,"schema_version":1,"payload":{},"signature":{}}',
            keyring=keyring(("release-1", keypair()[1], "active")),
            now=NOW,
        )
    with pytest.raises(cm.MetadataError, match="Malformed JSON"):
        cm.parse_json_strict(b'{"schema_version":')
    with pytest.raises(cm.MetadataError, match="UTF-8"):
        cm.parse_json_strict(b"\xff\xfe")
    private, public = keypair()
    kr = keyring(("release-1", public, "active"))

    def signed(payload):
        return cm.sign_payload(payload, private, "release-1", keyring=kr)

    invalid_cases = [
        (lambda: signed(make_release_payload(sequence=0)), "Invalid sequence"),
        (lambda: signed(make_release_payload(sequence=cm.MAX_SEQUENCE + 1)), "Invalid sequence"),
        (lambda: signed(make_release_payload(artifact_length=0)), "Invalid artifact.length"),
        (lambda: signed(make_release_payload(artifact_length=cm.MAX_ARTIFACT_BYTES + 1)), "Invalid artifact.length"),
        (lambda: signed(make_release_payload(artifact_name="../escape.zip")), "Invalid artifact.name"),
        (lambda: signed(make_release_payload(source_commit="0" * 39)), "Invalid source_commit"),
        (lambda: signed(make_release_payload(platform="linux/arm64")), "Unsupported platform"),
        (lambda: signed(make_release_payload(channel="production")), "Unsupported channel"),
        (lambda: signed(make_release_payload(issued_at=NOW.replace(tzinfo=None))), "timezone-aware"),
    ]
    unsigned_extra = make_release_payload()
    unsigned_extra["unexpected"] = "field"
    invalid_cases.append((lambda: signed(unsigned_extra), "unexpected fields"))
    for action, message in invalid_cases:
        with pytest.raises(cm.MetadataError, match=message):
            action()


def test_wrong_digest_platform_channel_version_and_mixed_metadata_are_rejected(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    result = channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    raw = transport.read_pointer("staging").data
    with pytest.raises(cm.MetadataError, match="Channel mismatch"):
        cm.verify_signed_document(raw, keyring=kr, now=NOW, expected_kind="channel", expected_channel="stable")
    with pytest.raises(cm.MetadataError, match="Platform mismatch"):
        cm.verify_signed_document(raw, keyring=kr, now=NOW, expected_kind="channel", expected_platform="windows/amd64")
    with pytest.raises(cm.MetadataError, match="Version mismatch"):
        cm.verify_signed_document(raw, keyring=kr, now=NOW, expected_kind="channel", expected_version="1.0.0-beta.2")
    with pytest.raises(cm.MetadataError, match="Artifact digest mismatch"):
        cm.verify_signed_document(raw, keyring=kr, now=NOW, expected_kind="channel", expected_artifact_sha256="0" * 64)
    with pytest.raises(cm.MetadataError, match="OCI digest mismatch"):
        cm.verify_signed_document(raw, keyring=kr, now=NOW, expected_kind="channel", expected_oci_digest="sha256:" + "0" * 64)
    envelope = json.loads(raw)
    release_raw = transport.get_immutable(
        channel_publish._release_metadata_key(envelope["payload"]["release_metadata_sha256"])
    )
    assert release_raw is not None
    mixed_payload = deepcopy(envelope["payload"])
    mixed_payload["artifact"]["sha256"] = "c" * 64
    mixed_raw = cm.sign_payload(mixed_payload, private, key_id, keyring=kr)
    with pytest.raises(cm.MetadataError):
        cm.verify_release_pair(mixed_raw, release_raw, keyring=kr, now=NOW)
    artifact_raw = transport.get_immutable(channel_publish._artifact_key(result["artifact"]["sha256"]))
    assert artifact_raw is not None
    with pytest.raises(cm.MetadataError, match="Artifact length mismatch"):
        cm.verify_artifact_bytes(artifact_raw[:-1], envelope["payload"])
    with pytest.raises(cm.MetadataError, match="Artifact digest mismatch"):
        cm.verify_artifact_bytes(b"x" * len(artifact_raw), envelope["payload"])


def test_rollback_and_non_increasing_sequence_are_rejected(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    versions = ["1.0.0-beta.1", "1.0.0-beta.2"]
    # Seed both qualified releases before publishing.
    seed_release(output_root, tmp_path / "builds", "1.0.0-beta.2")
    channel_publish.publish_release(
        output_root, versions[0], transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    old_raw = transport.read_pointer("staging").data
    channel_publish.publish_release(
        output_root, versions[1], transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    current_raw = transport.read_pointer("staging").data
    with pytest.raises(cm.SequenceError, match="rollback"):
        cm.verify_signed_document(old_raw, keyring=kr, now=NOW, expected_kind="channel", previous=current_raw)
    current_payload = json.loads(current_raw)["payload"]
    equal_sequence_payload = deepcopy(current_payload)
    equal_sequence_payload["issued_at"] = cm.format_utc(NOW + timedelta(seconds=1))
    equal_sequence_raw = cm.sign_payload(equal_sequence_payload, private, key_id, keyring=kr)
    with pytest.raises(cm.SequenceError, match="non-increasing"):
        cm.verify_signed_document(equal_sequence_raw, keyring=kr, now=NOW, expected_kind="channel", previous=current_raw)


def test_publish_retry_idempotent_and_pointer_written_last(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = RecordingTransport(LocalFileTransport(repo))
    first = channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    assert first["status"] == "published"
    assert transport.events[-1] == ("cas_pointer", "staging", None)
    assert all(event[0] == "put_immutable" for event in transport.events[:-1])
    pointer_after_first = transport.read_pointer("staging").data
    transport.events.clear()
    second = channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    assert second["status"] == "unchanged"
    assert second["sequence"] == first["sequence"] == 1
    assert transport.events == []
    assert transport.read_pointer("staging").data == pointer_after_first


def test_cas_failure_preserves_previous_pointer_and_retry_succeeds(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    seed_release(output_root, tmp_path / "builds", "1.0.0-beta.2")
    inner = LocalFileTransport(repo)
    first = channel_publish.publish_release(
        output_root, "1.0.0-beta.1", transport=inner, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    previous_pointer = inner.read_pointer("staging").data
    failing = FailCasOnceTransport(inner)
    with pytest.raises(CasConflict, match="simulated"):
        channel_publish.publish_release(
            output_root,
            "1.0.0-beta.2",
            transport=failing,
            keyring=kr,
            signing_key=private,
            key_id=key_id,
            apply=True,
            now=NOW,
        )
    assert inner.read_pointer("staging").data == previous_pointer
    index = inventory.read_index(output_root)
    assert index["releases"]["1.0.0-beta.1"]["active_channels"] == ["staging"]
    assert "active_channels" not in index["releases"]["1.0.0-beta.2"]
    # Immutable v2 artifacts were written before the failed pointer CAS.
    v2_sha = index["releases"]["1.0.0-beta.2"]["sha256"]
    assert inner.get_immutable(channel_publish._artifact_key(v2_sha)) is not None
    # Retry sees the old pointer, rewrites immutables idempotently, and updates the pointer last.
    retry = channel_publish.publish_release(
        output_root,
        "1.0.0-beta.2",
        transport=inner,
        keyring=kr,
        signing_key=private,
        key_id=key_id,
        apply=True,
        now=NOW,
    )
    assert retry["status"] == "published"
    assert retry["sequence"] == 2
    assert inner.read_pointer("staging").data != previous_pointer
    verified = cm.verify_signed_document(
        inner.read_pointer("staging").data,
        keyring=kr,
        now=NOW,
        expected_kind="channel",
        expected_version="1.0.0-beta.2",
        previous=previous_pointer,
    )
    assert verified.payload["sequence"] == 2
    with pytest.raises(CasConflict):
        inner.cas_pointer("staging", "0" * 64, previous_pointer)
    assert inner.read_pointer("staging").data != previous_pointer


def test_republishing_same_version_with_different_artifact_is_refused_without_overwrite(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    first = channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    pointer_before = transport.read_pointer("staging").data
    old_artifact = transport.get_immutable(channel_publish._artifact_key(first["artifact"]["sha256"]))
    assert old_artifact is not None

    other_root = tmp_path / "other-releases"
    replacement_zip, _ = seed_release(other_root, tmp_path / "other-builds", marker="changed payload\n")
    qualified_zip = output_root / "qualified" / VERSION / replacement_zip.name
    qualified_zip.write_bytes(replacement_zip.read_bytes())
    _write_sidecar_and_index(output_root, qualified_zip, VERSION)

    with pytest.raises(channel_publish.PublicationError, match="different immutable target"):
        channel_publish.publish_release(
            output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
        )
    assert transport.read_pointer("staging").data == pointer_before
    assert transport.get_immutable(channel_publish._artifact_key(first["artifact"]["sha256"])) == old_artifact


def test_immutable_transport_refuses_overwrite_of_assets_tags_and_digests(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    transport = LocalFileTransport(repo)
    key = channel_publish._artifact_key("a" * 64)
    assert transport.put_immutable(key, b"first") == "created"
    assert transport.put_immutable(key, b"first") == "unchanged"
    with pytest.raises(ImmutableConflict):
        transport.put_immutable(key, b"second")
    assert transport.get_immutable(key) == b"first"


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


@pytest.mark.parametrize("kind", ["corrupt", "truncated"])
def test_corrupt_or_truncated_artifact_is_rejected_before_publish(tmp_path: Path, kind: str) -> None:
    output_root = tmp_path / "releases"
    zip_path, _ = seed_release(output_root, tmp_path / "builds")
    if kind == "truncated":
        raw = zip_path.read_bytes()
        zip_path.write_bytes(raw[: len(raw) // 2])
    else:
        _make_corrupt_valid_zip(zip_path)
    _write_sidecar_and_index(output_root, zip_path, VERSION)
    private, public = keypair()
    kr = keyring(("release-1", public, "active"))
    transport = LocalFileTransport(tmp_path / "repo")
    with pytest.raises(channel_publish.PublicationError, match="ZIP verification failed"):
        channel_publish.publish_release(
            output_root,
            VERSION,
            transport=transport,
            keyring=kr,
            signing_key=private,
            key_id="release-1",
            apply=True,
            now=NOW,
        )
    assert transport.read_pointer("staging") is None


@pytest.mark.parametrize(
    ("qualification", "state", "match"),
    [
        ({"linux": "PASS", "windows": "PASS"}, "candidate", "not qualified"),
        ({"linux": "PASS", "windows": "NOT_RUN"}, "qualified", "windows/amd64.*NOT_RUN"),
        ({"linux": "PASS", "windows": "FAIL"}, "qualified", "windows/amd64.*FAIL"),
        ({"linux": "NOT_RUN", "windows": "PASS"}, "qualified", "linux/amd64.*NOT_RUN"),
    ],
)
def test_candidate_and_required_platform_qualification_gate_blocks_publish(
    tmp_path: Path, qualification: dict, state: str, match: str
) -> None:
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds", state=state, qualification=qualification)
    private, public = keypair()
    kr = keyring(("release-1", public, "active"))
    transport = LocalFileTransport(tmp_path / "repo")
    with pytest.raises(channel_publish.QualificationError, match=match):
        channel_publish.publish_release(
            output_root,
            VERSION,
            transport=transport,
            keyring=kr,
            signing_key=private,
            key_id="release-1",
            apply=True,
            now=NOW,
        )
    assert transport.read_pointer("staging") is None


def test_withdrawal_is_monotonic_idempotent_and_preserves_metadata_sequence(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    seed_release(output_root, tmp_path / "builds", "1.0.0-beta.2")
    transport = LocalFileTransport(repo)
    published = channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    previous_pointer = transport.read_pointer("staging").data
    withdrawn = channel_publish.withdraw_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    assert withdrawn["status"] == "withdrawn"
    assert withdrawn["sequence"] == published["sequence"] + 1
    pointer = transport.read_pointer("staging")
    doc = cm.verify_signed_document(
        pointer.data, keyring=kr, now=NOW, expected_kind="channel", previous=previous_pointer
    )
    assert doc.payload["action"] == "withdraw"
    assert doc.payload["withdrawn_version"] == VERSION
    assert doc.payload["version"] is None
    assert doc.payload["release_metadata_sha256"] is None
    assert doc.payload["sequence"] == 2
    index = inventory.read_index(output_root)
    assert index["releases"][VERSION]["active_channels"] == []
    assert index["releases"][VERSION]["distributed"] is True
    assert index["releases"][VERSION]["channel_sequences"]["staging"] == 2
    # Retry is idempotent and does not increment sequence or rewrite the pointer.
    retry = channel_publish.withdraw_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    assert retry["status"] == "unchanged"
    assert retry["sequence"] == 2
    assert transport.read_pointer("staging").data == pointer.data
    with pytest.raises(channel_publish.PublicationError, match="different version"):
        channel_publish.withdraw_release(
            output_root,
            "1.0.0-beta.2",
            transport=transport,
            keyring=kr,
            signing_key=private,
            key_id=key_id,
            apply=True,
            now=NOW,
        )
    with pytest.raises(cm.SequenceError):
        cm.verify_signed_document(previous_pointer, keyring=kr, now=NOW, expected_kind="channel", previous=pointer.data)


def test_retention_protects_active_pinned_distributed_and_withdrawn_releases(tmp_path: Path) -> None:
    output_root = tmp_path / "releases"
    versions = {
        "published": "1.0.0-published",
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
    private, public = keypair()
    kr = keyring(("release-1", public, "active"))
    transport = LocalFileTransport(tmp_path / "repo")
    channel_publish.publish_release(
        output_root,
        versions["published"],
        transport=transport,
        keyring=kr,
        signing_key=private,
        key_id="release-1",
        apply=True,
        now=NOW,
    )
    channel_publish.publish_release(
        output_root,
        versions["withdrawn"],
        transport=transport,
        keyring=kr,
        signing_key=private,
        key_id="release-1",
        apply=True,
        now=NOW,
    )
    channel_publish.withdraw_release(
        output_root,
        versions["withdrawn"],
        transport=transport,
        keyring=kr,
        signing_key=private,
        key_id="release-1",
        apply=True,
        now=NOW,
    )
    candidates = retention.retention_candidates(output_root, limit=0)
    assert [path.name for path in candidates] == [versions["free"]]
    index = inventory.read_index(output_root)
    assert index["releases"][versions["published"]]["distributed"] is True
    assert index["releases"][versions["withdrawn"]]["distributed"] is True
    assert index["releases"][versions["active"]]["active_channels"] == ["staging"]
    assert index["releases"][versions["pinned"]]["pinned"] is True


def test_stable_channel_is_never_default_and_cli_default_is_read_only(tmp_path: Path, capsys) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    default_result = channel_publish.publish_release(
        output_root, VERSION, transport=LocalFileTransport(repo), keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    assert default_result["channel"] == "staging"
    transport = LocalFileTransport(repo)
    assert transport.read_pointer("staging") is not None
    assert transport.read_pointer("stable") is None
    assert inventory.read_index(output_root)["releases"][VERSION]["active_channels"] == ["staging"]
    with pytest.raises(channel_publish.PolicyError, match="allow_stable"):
        channel_publish.publish_release(
            output_root,
            VERSION,
            transport=transport,
            keyring=kr,
            signing_key=private,
            key_id=key_id,
            channel="stable",
            apply=True,
            now=NOW,
        )
    assert transport.read_pointer("stable") is None
    with pytest.raises(channel_publish.PolicyError, match="allow_stable"):
        channel_publish.publish_release(
            output_root,
            VERSION,
            transport=transport,
            keyring=kr,
            signing_key=None,
            channel="stable",
            apply=False,
            now=NOW,
        )
    stable_result = channel_publish.publish_release(
        output_root,
        VERSION,
        transport=transport,
        keyring=kr,
        signing_key=private,
        key_id=key_id,
        channel="stable",
        allow_stable=True,
        apply=True,
        now=NOW,
    )
    assert stable_result["status"] == "published"
    assert transport.read_pointer("stable") is not None
    assert sorted(inventory.read_index(output_root)["releases"][VERSION]["active_channels"]) == ["stable", "staging"]

    # CLI parser defaults: staging, dry-run (no --apply).
    public_hex = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    keyring_path = tmp_path / "keyring.json"
    write_keyring_file(keyring_path, (key_id, public_hex, "active"))
    parsed = cli.parser().parse_args(["publish", "--version", VERSION, "--keyring", str(keyring_path)])
    assert parsed.channel == "staging"
    assert parsed.apply is False
    assert parsed.dry_run is False
    cli_repo = tmp_path / "cli-repo"
    index_before = (output_root / "release-index.json").read_bytes()
    code = cli.main(
        [
            "--output-root",
            str(output_root),
            "publish",
            "--version",
            VERSION,
            "--keyring",
            str(keyring_path),
            "--repository",
            str(cli_repo),
            "--now",
            cm.format_utc(NOW),
        ]
    )
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["dry_run"] is True
    assert printed["status"] in {"planned", "unchanged"}
    assert printed["channel"] == "staging"
    assert not cli_repo.exists()
    assert (output_root / "release-index.json").read_bytes() == index_before


def test_promote_release_to_stable_is_explicit_and_preserves_staging(tmp_path: Path) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    staging_pointer = transport.read_pointer("staging").data
    promoted = channel_publish.promote_release(
        output_root,
        VERSION,
        transport=transport,
        keyring=kr,
        signing_key=private,
        key_id=key_id,
        from_channel="staging",
        to_channel="stable",
        allow_stable=True,
        apply=True,
        now=NOW,
    )
    assert promoted["status"] == "promoted"
    assert promoted["channel"] == "stable"
    assert promoted["sequence"] == 1
    assert transport.read_pointer("staging").data == staging_pointer
    stable_doc = cm.verify_signed_document(
        transport.read_pointer("stable").data,
        keyring=kr,
        now=NOW,
        expected_kind="channel",
        expected_channel="stable",
        expected_version=VERSION,
    )
    assert stable_doc.payload["action"] == "promote"
    assert sorted(inventory.read_index(output_root)["releases"][VERSION]["active_channels"]) == ["stable", "staging"]
    with pytest.raises(channel_publish.PolicyError, match="allow_stable"):
        channel_publish.promote_release(
            output_root,
            VERSION,
            transport=transport,
            keyring=kr,
            signing_key=None,
            from_channel="staging",
            to_channel="stable",
            allow_stable=False,
            apply=False,
            now=NOW,
        )


def test_key_rotation_and_revocation_metadata(tmp_path: Path) -> None:
    output_root, repo, kr1, private1, key_id1 = publish_fixture(tmp_path)
    private2, public2 = keypair()
    seed_release(output_root, tmp_path / "builds", "1.0.0-beta.2")
    transport = LocalFileTransport(repo)
    channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr1, signing_key=private1, key_id=key_id1, apply=True, now=NOW
    )
    first_pointer = transport.read_pointer("staging").data
    both = keyring((key_id1, keyring_public_hex(private1), "active"), ("release-2", public2, "active"))
    rotated = channel_publish.publish_release(
        output_root,
        "1.0.0-beta.2",
        transport=transport,
        keyring=both,
        signing_key=private2,
        key_id="release-2",
        apply=True,
        now=NOW,
    )
    second_pointer = transport.read_pointer("staging").data
    assert rotated["sequence"] == 2
    second_doc = cm.verify_signed_document(
        second_pointer, keyring=both, now=NOW, expected_kind="channel", previous=first_pointer
    )
    assert second_doc.payload["key_policy"]["previous_key_id"] == key_id1
    retired = keyring((key_id1, keyring_public_hex(private1), "retired"), ("release-2", public2, "active"))
    assert cm.verify_signed_document(first_pointer, keyring=retired, now=NOW, expected_kind="channel").key_id == key_id1
    revoked = keyring((key_id1, keyring_public_hex(private1), "revoked"), ("release-2", public2, "active"))
    with pytest.raises(cm.KeyPolicyError, match="revoked"):
        cm.verify_signed_document(first_pointer, keyring=revoked, now=NOW, expected_kind="channel")
    assert cm.verify_signed_document(second_pointer, keyring=revoked, now=NOW, expected_kind="channel").key_id == "release-2"

    # Rotating key id without previous_key_id metadata is rejected.
    bad_payload = deepcopy(second_doc.payload)
    bad_payload["sequence"] = 3
    bad_payload["issued_at"] = cm.format_utc(NOW)
    bad_payload["expires_at"] = cm.format_utc(NOW + timedelta(days=14))
    bad_payload["key_policy"] = cm.make_key_policy(previous_key_id=None, revoked_key_ids=[])
    bad_raw = cm.sign_payload(bad_payload, private2, "release-2", keyring=both)
    with pytest.raises(cm.KeyPolicyError, match="previous_key_id"):
        cm.verify_signed_document(bad_raw, keyring=both, now=NOW, expected_kind="channel", previous=first_pointer)

    # A metadata document cannot revoke the key that signs it.
    self_revoked = deepcopy(second_doc.payload)
    self_revoked["sequence"] = 3
    self_revoked["key_policy"] = cm.make_key_policy(previous_key_id=key_id1, revoked_key_ids=["release-2"])
    with pytest.raises(cm.KeyPolicyError, match="it revokes"):
        cm.sign_payload(self_revoked, private2, "release-2", keyring=both)


def keyring_public_hex(private: Ed25519PrivateKey) -> str:
    return private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def test_cli_publish_defaults_to_dry_run_and_requires_apply_and_stable_opt_in(tmp_path: Path, capsys) -> None:
    output_root = tmp_path / "releases"
    seed_release(output_root, tmp_path / "builds")
    private, public = keypair()
    keyring_file = tmp_path / "keyring.json"
    key_file = tmp_path / "signing.key"
    write_keyring_file(keyring_file, ("release-1", public, "active"))
    write_private_key_file(key_file, private)
    repo = tmp_path / "repo"
    now_text = cm.format_utc(NOW)
    base = [
        "--output-root",
        str(output_root),
        "publish",
        "--version",
        VERSION,
        "--keyring",
        str(keyring_file),
        "--repository",
        str(repo),
        "--now",
        now_text,
    ]
    assert cli.main(base) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["dry_run"] is True
    assert planned["status"] == "planned"
    assert planned["channel"] == "staging"
    assert not repo.exists()

    apply_args = base + ["--apply", "--signing-key", str(key_file), "--key-id", "release-1"]
    assert cli.main(apply_args) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["dry_run"] is False
    assert applied["status"] == "published"
    transport = LocalFileTransport(repo)
    assert transport.read_pointer("staging") is not None

    stable_args = [
        "--output-root",
        str(output_root),
        "publish",
        "--version",
        VERSION,
        "--channel",
        "stable",
        "--keyring",
        str(keyring_file),
        "--repository",
        str(repo),
        "--now",
        now_text,
        "--apply",
        "--signing-key",
        str(key_file),
        "--key-id",
        "release-1",
    ]
    assert cli.main(stable_args) == 1
    assert "allow_stable" in capsys.readouterr().err
    assert transport.read_pointer("stable") is None


def test_channel_cli_verify_and_inspect_are_read_only(tmp_path: Path, capsys) -> None:
    output_root, repo, kr, private, key_id = publish_fixture(tmp_path)
    transport = LocalFileTransport(repo)
    published = channel_publish.publish_release(
        output_root, VERSION, transport=transport, keyring=kr, signing_key=private, key_id=key_id, apply=True, now=NOW
    )
    pointer = transport.read_pointer("staging")
    envelope = json.loads(pointer.data)
    release_raw = transport.get_immutable(
        channel_publish._release_metadata_key(envelope["payload"]["release_metadata_sha256"])
    )
    assert release_raw is not None
    metadata_file = tmp_path / "channel.json"
    release_file = tmp_path / "release.json"
    metadata_file.write_bytes(pointer.data)
    release_file.write_bytes(release_raw)
    keyring_file = tmp_path / "keyring.json"
    write_keyring_file(keyring_file, (key_id, keyring_public_hex(private), "active"))
    now_text = cm.format_utc(NOW)
    pointer_before = pointer.data
    code = cli.main(
        [
            "--output-root",
            str(output_root),
            "channel",
            "verify",
            "--metadata",
            str(metadata_file),
            "--release-metadata",
            str(release_file),
            "--keyring",
            str(keyring_file),
            "--channel",
            "staging",
            "--version",
            VERSION,
            "--platform",
            "linux/amd64",
            "--sha256",
            published["artifact"]["sha256"],
            "--oci-digest",
            published["oci"]["digest"],
            "--now",
            now_text,
        ]
    )
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["verified"] is True
    assert output["channel"] == "staging"
    assert output["sequence"] == 1
    assert output["action"] == "publish"
    assert output["version"] == VERSION
    assert output["metadata_sha256"] == hashlib.sha256(pointer.data).hexdigest()
    code = cli.main(
        [
            "--output-root",
            str(output_root),
            "channel",
            "inspect",
            "--metadata",
            str(metadata_file),
            "--release-metadata",
            str(release_file),
            "--keyring",
            str(keyring_file),
            "--now",
            now_text,
        ]
    )
    assert code == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["verified"] is True
    assert inspected["channel"]["version"] == VERSION
    assert inspected["channel"]["artifact"]["sha256"] == published["artifact"]["sha256"]
    assert inspected["release"]["oci"]["digest"] == published["oci"]["digest"]
    assert transport.read_pointer("staging").data == pointer_before
