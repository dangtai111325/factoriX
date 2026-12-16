"""Minimal TUF channel publication, promotion and withdrawal orchestration."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping, Sequence
import zipfile

from . import channel as ch
from . import inventory, packaging, registry_oci
from .channel_store import (
    CasConflict,
    ImmutableConflict,
    StaticRepositoryStore,
    StoreError,
)

DEFAULT_CHANNEL = "staging"
DEFAULT_PLATFORM = "linux/amd64"
DEFAULT_REPOSITORY_NAME = "channel-repository"
DEFAULT_MINIMUM_AGENT = "1.0.0"
DEFAULT_MINIMUM_CONFIG_SCHEMA = 1
REQUIRED_QUALIFICATIONS = {
    "linux/amd64": "linux",
    "windows/amd64": "windows",
}

# Re-exported error hierarchy for callers/tests.
ChannelError = ch.ChannelError
TufDependencyError = ch.TufDependencyError
MetadataError = ch.MetadataError
RepositoryStateError = ch.RepositoryStateError
PolicyError = ch.PolicyError
PublicationError = ch.PublicationError
QualificationError = ch.QualificationError


@dataclass(frozen=True)
class QualifiedRelease:
    version: str
    platform: str
    source_commit: str
    zip_path: Path
    artifact_name: str
    sha256: str
    length: int
    oci_reference: str
    oci_manifest_digest: str
    oci_config_identity: str
    minimum_agent: str
    minimum_config_schema: int
    manifest_sha256: str
    package_fingerprint: str
    compose_sha256: str
    remote_oci: dict[str, Any] | None = None
    app_contract: dict[str, Any] | None = None

    def artifact(self) -> dict[str, Any]:
        return {"name": self.artifact_name, "length": self.length, "sha256": self.sha256}

    def package_provenance(self, release_metadata_sha256: str) -> dict[str, Any]:
        return ch.validate_package_provenance(
            {
                "schema_version": 1,
                "artifact_sha256": self.sha256,
                "release_metadata_sha256": release_metadata_sha256,
                "manifest_sha256": self.manifest_sha256,
                "package_fingerprint": self.package_fingerprint,
                "compose_sha256": self.compose_sha256,
            },
            expected_artifact_sha256=self.sha256,
            expected_release_metadata_sha256=release_metadata_sha256,
        )

    def oci(self) -> dict[str, str]:
        return {
            "reference": self.oci_reference,
            "manifest_digest": self.oci_manifest_digest,
            "config_identity": self.oci_config_identity,
        }

    def compatibility(self) -> dict[str, Any]:
        return {"minimum_agent": self.minimum_agent, "minimum_config_schema": self.minimum_config_schema}

    def release_metadata(self) -> dict[str, Any]:
        values = dict(
            version=self.version,
            source_commit=self.source_commit,
            platform=self.platform,
            artifact_name=self.artifact_name,
            artifact_length=self.length,
            artifact_sha256=self.sha256,
            oci_reference=self.oci_reference,
            oci_manifest_digest=self.oci_manifest_digest,
            oci_config_identity=self.oci_config_identity,
            minimum_agent=self.minimum_agent,
            minimum_config_schema=self.minimum_config_schema,
        )
        if self.remote_oci is not None:
            values["remote_oci"] = self.remote_oci
            if self.app_contract is not None:
                values["app_contract"] = self.app_contract
        return ch.make_release_metadata(**values)


@dataclass
class ChannelState:
    root_md: Any
    timestamp_md: Any
    snapshot_md: Any
    targets_md: Any
    versions: dict[str, int]
    latest_sha: dict[str, str | None]
    pointer: dict[str, Any] | None
    pointer_target: Any | None
    release: dict[str, Any] | None
    release_target: Any | None
    artifact_target: Any | None
    package_provenance: dict[str, Any] | None = None


def _resolve_now(now: datetime | None) -> datetime:
    return ch.resolve_now(now)


def _as_store(repository: Path | StaticRepositoryStore) -> StaticRepositoryStore:
    if isinstance(repository, StaticRepositoryStore):
        return repository
    return StaticRepositoryStore(Path(repository))


def _read_small_regular(path: Path, *, max_bytes: int, label: str) -> bytes:
    if path.is_symlink():
        raise PublicationError(f"{label} must not be a symlink")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise PublicationError(f"Unable to open {label} safely") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PublicationError(f"{label} is not a regular file")
        if info.st_size <= 0 or info.st_size > max_bytes:
            raise PublicationError(f"{label} is empty or exceeds its size bound")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(max_bytes + 1)
        if not data or len(data) > max_bytes:
            raise PublicationError(f"{label} is empty or exceeds its size bound")
        return data
    finally:
        if fd >= 0:
            os.close(fd)


def _qualification_status(entry: Mapping[str, Any], platform: str) -> str | None:
    quals = entry.get("platform_qualification")
    if not isinstance(quals, dict):
        return None
    labels = (platform, REQUIRED_QUALIFICATIONS[platform])
    values: set[str] = set()
    for label in labels:
        if label in quals:
            raw = quals[label]
            if not isinstance(raw, str):
                return "MALFORMED"
            values.add(raw.strip().upper())
    if not values:
        return None
    if len(values) != 1:
        return "CONFLICT"
    return values.pop()


def require_qualified(
    entry: Mapping[str, Any], version: str, *, staging_upgrade_only: bool = False
) -> dict[str, str]:
    state = entry.get("state")
    if state != "qualified":
        raise QualificationError(f"Release {version} is not qualified (state={state!r}); candidate releases cannot be published")
    linux_status = _qualification_status(entry, "linux/amd64")
    if linux_status != "PASS":
        raise QualificationError(
            f"Release {version} is not qualified for required platform linux/amd64: {linux_status or 'MISSING'}"
        )
    windows_status = _qualification_status(entry, "windows/amd64")
    if staging_upgrade_only:
        if windows_status not in {None, "NOT_RUN", "PASS"}:
            raise QualificationError(
                f"Release {version} Windows qualification is {windows_status}; staging-upgrade-only accepts only "
                "NOT_RUN/MISSING/PASS and never fabricates Windows PASS"
            )
    elif windows_status != "PASS":
        raise QualificationError(
            f"Release {version} is not qualified for required platform windows/amd64: {windows_status or 'MISSING'}"
        )
    return {"linux/amd64": "PASS", "windows/amd64": windows_status or "MISSING"}


def _read_release_notes(zip_path: Path, version: str) -> str:
    entry = f"FactoriX-{version}/RELEASE-NOTES.md"
    try:
        with zipfile.ZipFile(zip_path) as archive:
            info = archive.getinfo(entry)
            if info.file_size > ch.MAX_APP_CONTRACT_RELEASE_NOTES_BYTES:
                raise PublicationError("Qualified ZIP release notes exceed the app_contract size bound")
            with archive.open(info) as stream:
                raw = stream.read(ch.MAX_APP_CONTRACT_RELEASE_NOTES_BYTES + 1)
    except PublicationError:
        raise
    except KeyError:
        raise PublicationError("Qualified ZIP is missing RELEASE-NOTES.md") from None
    except (OSError, zipfile.BadZipFile) as exc:
        raise PublicationError(f"Unable to read qualified ZIP release notes: {exc}") from None
    if len(raw) != info.file_size or len(raw) > ch.MAX_APP_CONTRACT_RELEASE_NOTES_BYTES:
        raise PublicationError("Qualified ZIP release notes are inconsistent or exceed the app_contract size bound")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PublicationError("Qualified ZIP release notes are not UTF-8") from None
    if len(text.encode("utf-8")) > ch.MAX_APP_CONTRACT_RELEASE_NOTES_BYTES:
        raise PublicationError("Qualified ZIP release notes exceed the app_contract size bound")
    return text


def _build_app_contract(manifest: Mapping[str, Any], release_notes: str) -> dict[str, Any]:
    alembic_head = manifest.get("alembic_head")
    if not isinstance(alembic_head, str) or not ch.ALEMBIC_HEAD_RE.fullmatch(alembic_head):
        raise PublicationError("Qualified release manifest has an invalid alembic_head")
    images = manifest.get("images")
    if not isinstance(images, Mapping):
        raise PublicationError("Release manifest is missing dependency image identities")
    dependencies: dict[str, dict[str, str]] = {}
    for name in ch.APP_CONTRACT_DEPENDENCIES:
        entry = images.get(name)
        if not isinstance(entry, Mapping):
            raise PublicationError(f"Release manifest is missing dependency image identity: {name}")
        dependency = {}
        for key in ("alias", "image_id", "manifest_digest"):
            value = entry.get(key)
            if not isinstance(value, str):
                raise PublicationError(f"Release manifest dependency {name} has an invalid {key}")
            dependency[key] = value
        dependencies[name] = dependency
    contract = {
        "alembic_head": alembic_head,
        "dependencies": dependencies,
        "release_notes": release_notes,
    }
    try:
        return ch.validate_app_contract(contract, expected_alembic_head=alembic_head)
    except ch.MetadataError as exc:
        raise PublicationError(f"Qualified release app_contract is invalid: {exc}") from exc


def load_qualified_release(
    output_root: Path,
    version: str,
    *,
    platform: str = DEFAULT_PLATFORM,
    staging_upgrade_only: bool = False,
) -> QualifiedRelease:
    ch.require_tuf()
    try:
        version = inventory.version_key(version)
    except ValueError as exc:
        raise PublicationError(str(exc)) from exc
    if platform not in ch.PLATFORMS:
        raise PublicationError(f"Unsupported platform: {platform!r}")
    index = inventory.read_index(output_root)
    entry = index["releases"].get(version)
    if entry is None:
        raise PublicationError(f"Release {version} is not present in the local release index")
    require_qualified(entry, version, staging_upgrade_only=staging_upgrade_only)
    qualified = output_root / "qualified"
    if qualified.is_symlink():
        raise PublicationError("Qualified release directory must not be a symlink")
    release_dir = qualified / version
    if release_dir.is_symlink() or not release_dir.is_dir():
        raise PublicationError(f"Qualified release directory is missing or unsafe for {version}")
    stem = f"FactoriX-{version}-{platform.replace('/', '-')}"
    names = [f"{stem}-online.zip", f"{stem}-offline.zip"]
    present = [name for name in names if os.path.lexists(release_dir / name)]
    if len(present) != 1:
        raise PublicationError(f"Qualified artifact must have exactly one canonical online or offline ZIP for {version}")
    artifact_name = present[0]
    zip_path = release_dir / artifact_name
    if zip_path.is_symlink() or not zip_path.is_file():
        raise PublicationError(f"Qualified artifact is missing or unsafe: {artifact_name}")
    sidecar = zip_path.with_suffix(zip_path.suffix + ".sha256")
    if sidecar.is_symlink() or not sidecar.is_file():
        raise PublicationError(f"Qualified artifact is missing its adjacent checksum: {sidecar.name}")
    try:
        zip_info = zip_path.lstat()
    except OSError as exc:
        raise PublicationError(f"Unable to stat qualified artifact: {artifact_name}") from exc
    if not stat.S_ISREG(zip_info.st_mode):
        raise PublicationError(f"Qualified artifact is not a regular file: {artifact_name}")
    if zip_info.st_size <= 0 or zip_info.st_size > ch.MAX_ARTIFACT_BYTES:
        raise PublicationError("Qualified artifact is empty or exceeds its size bound")

    sidecar_data = _read_small_regular(sidecar, max_bytes=4096, label="artifact checksum sidecar")
    try:
        sidecar_text = sidecar_data.decode("ascii")
    except UnicodeDecodeError as exc:
        raise PublicationError("Artifact checksum sidecar is not ASCII") from exc
    match = re.fullmatch(r"([0-9a-f]{64}) [ *]([^\r\n]+)\r?\n?", sidecar_text)
    if not match or match.group(2) != artifact_name:
        raise PublicationError("Artifact checksum sidecar is malformed or names a different artifact")
    declared_sidecar_sha = match.group(1)

    # Exact ZIP verification (streams entry checksums, bounded by packaging limits).
    try:
        verified = packaging.verify_qualified_zip(zip_path, max_bytes=ch.MAX_ARTIFACT_BYTES)
    except Exception as exc:
        raise PublicationError(f"Exact ZIP verification failed for {artifact_name}: {exc}") from exc
    manifest = verified.manifest
    expected_schema = 2 if artifact_name.endswith("-online.zip") else 1
    if manifest.get("schema_version") != expected_schema:
        raise PublicationError("Qualified artifact filename does not match its package profile")
    observed_sha = verified.zip_sha256
    observed_length = verified.zip_length
    if observed_sha != declared_sidecar_sha:
        raise PublicationError("Qualified artifact digest does not match its adjacent checksum")
    if entry.get("sha256") != observed_sha:
        raise PublicationError("Release index artifact digest does not match the qualified artifact")
    source_commit = manifest.get("source_commit")
    if not isinstance(source_commit, str) or not ch.COMMIT_RE.fullmatch(source_commit):
        raise PublicationError("Release manifest has an invalid source commit")
    if manifest.get("version") != version:
        raise PublicationError("Release manifest version does not match the qualified version")
    if entry.get("source_commit") != source_commit:
        raise PublicationError("Release index source commit does not match the verified manifest")
    images = manifest.get("images")
    app = images.get("app") if isinstance(images, dict) else None
    if not isinstance(app, dict):
        raise PublicationError("Release manifest is missing app image identity")
    oci_reference = app.get("alias")
    oci_manifest_digest = app.get("manifest_digest")
    oci_config_identity = app.get("image_id")
    if not isinstance(oci_reference, str) or not ch.OCI_REF_RE.fullmatch(oci_reference):
        raise PublicationError("Release manifest has an invalid OCI reference")
    if not isinstance(oci_manifest_digest, str) or not ch.OCI_DIGEST_RE.fullmatch(oci_manifest_digest):
        raise PublicationError("Release manifest is missing a valid OCI manifest digest")
    if not isinstance(oci_config_identity, str) or not ch.OCI_DIGEST_RE.fullmatch(oci_config_identity):
        raise PublicationError("Release manifest is missing a valid local OCI config identity")
    raw_compat = entry.get("compatibility")
    if raw_compat is None:
        compatibility = {
            "minimum_agent": DEFAULT_MINIMUM_AGENT,
            "minimum_config_schema": DEFAULT_MINIMUM_CONFIG_SCHEMA,
        }
    else:
        try:
            compatibility = ch.validate_compatibility(raw_compat)
        except ch.MetadataError as exc:
            raise PublicationError(f"Release index compatibility metadata is invalid: {exc}") from exc
    app_contract = None
    if expected_schema == 2:
        app_contract = _build_app_contract(manifest, _read_release_notes(zip_path, version))
    return QualifiedRelease(
        version=version,
        platform=platform,
        source_commit=source_commit,
        zip_path=zip_path,
        artifact_name=artifact_name,
        sha256=observed_sha,
        length=observed_length,
        oci_reference=oci_reference,
        oci_manifest_digest=oci_manifest_digest,
        oci_config_identity=oci_config_identity,
        minimum_agent=compatibility["minimum_agent"],
        minimum_config_schema=compatibility["minimum_config_schema"],
        manifest_sha256=verified.manifest_sha256,
        package_fingerprint=verified.package_fingerprint,
        compose_sha256=verified.compose_sha256,
        app_contract=app_contract,
    )


def _verify_state_chain(store: StaticRepositoryStore, channel: str, *, require_root: bool = True) -> ChannelState | None:
    ch.require_tuf()
    root_bytes = store.read_metadata(channel, "root")
    if root_bytes is None:
        if not require_root:
            return None
        raise PublicationError(f"TUF repository is not initialized for channel {channel!r}; run `channel init --apply` first")
    timestamp_bytes = store.read_metadata(channel, "timestamp")
    if timestamp_bytes is None:
        raise PublicationError("TUF repository timestamp metadata is missing")
    latest_sha = {
        "root": store.read_metadata_sha256(channel, "root"),
        "timestamp": store.read_metadata_sha256(channel, "timestamp"),
        "targets": None,
        "snapshot": None,
    }
    try:
        root_md = ch.Metadata.from_bytes(root_bytes)
        if not isinstance(root_md.signed, ch.Root):
            raise PublicationError("Repository root metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Root.type, root_md.signed_bytes, root_md.signatures)
        timestamp_md = ch.Metadata.from_bytes(timestamp_bytes)
        if not isinstance(timestamp_md.signed, ch.Timestamp):
            raise PublicationError("Repository timestamp metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Timestamp.type, timestamp_md.signed_bytes, timestamp_md.signatures)
        snapshot_version = timestamp_md.signed.snapshot_meta.version
        snapshot_bytes = store.read_versioned_metadata(channel, "snapshot", snapshot_version)
        if snapshot_bytes is None:
            raise PublicationError("Repository snapshot metadata referenced by timestamp is missing")
        snapshot_md = ch.Metadata.from_bytes(snapshot_bytes)
        if not isinstance(snapshot_md.signed, ch.Snapshot):
            raise PublicationError("Repository snapshot metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Snapshot.type, snapshot_md.signed_bytes, snapshot_md.signatures)
        timestamp_md.signed.snapshot_meta.verify_length_and_hashes(snapshot_bytes)
        if snapshot_md.signed.version != snapshot_version:
            raise PublicationError("Repository snapshot version does not match timestamp metadata")
        targets_meta = snapshot_md.signed.meta.get("targets.json")
        if targets_meta is None:
            raise PublicationError("Repository snapshot metadata does not list targets.json")
        targets_version = targets_meta.version
        targets_bytes = store.read_versioned_metadata(channel, "targets", targets_version)
        if targets_bytes is None:
            raise PublicationError("Repository targets metadata referenced by snapshot is missing")
        targets_md = ch.Metadata.from_bytes(targets_bytes)
        if not isinstance(targets_md.signed, ch.Targets):
            raise PublicationError("Repository targets metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Targets.type, targets_md.signed_bytes, targets_md.signatures)
        targets_meta.verify_length_and_hashes(targets_bytes)
        if targets_md.signed.version != targets_version:
            raise PublicationError("Repository targets version does not match snapshot metadata")
    except PublicationError:
        raise
    except Exception as exc:
        raise PublicationError(f"Invalid TUF repository metadata: {exc}") from exc

    pointer: dict[str, Any] | None = None
    pointer_target = None
    release: dict[str, Any] | None = None
    release_target = None
    artifact_target = None
    package_provenance: dict[str, Any] | None = None
    pointer_path = ch.pointer_target_path(channel)
    pointer_target = targets_md.signed.targets.get(pointer_path)
    if pointer_target is not None:
        pointer_sha = pointer_target.hashes.get("sha256")
        if not isinstance(pointer_sha, str):
            raise PublicationError("Channel pointer target is missing a SHA-256 hash")
        pointer_bytes = store.read_target_bytes(channel, pointer_path, pointer_sha, max_bytes=ch.MAX_METADATA_BYTES)
        if pointer_bytes is None:
            raise PublicationError("Channel pointer target file is missing")
        try:
            pointer_target.verify_length_and_hashes(pointer_bytes)
            pointer = ch.validate_pointer(ch.parse_json_strict(pointer_bytes), expected_channel=channel)
        except Exception as exc:
            raise PublicationError(f"Invalid channel pointer metadata: {exc}") from exc
        if pointer["action"] != "withdraw":
            expected_release_path = ch.release_target_path(pointer["version"], pointer["platform"])
            if pointer["release_target"] != expected_release_path:
                raise PublicationError("Channel pointer references an unexpected release metadata path")
            release_path = pointer["release_target"]
            release_target = targets_md.signed.targets.get(release_path)
            if release_target is None:
                raise PublicationError("Channel pointer references missing release metadata target")
            release_sha = release_target.hashes.get("sha256")
            if not isinstance(release_sha, str):
                raise PublicationError("Release metadata target is missing a SHA-256 hash")
            release_bytes = store.read_target_bytes(channel, release_path, release_sha, max_bytes=ch.MAX_METADATA_BYTES)
            if release_bytes is None:
                raise PublicationError("Release metadata target file is missing")
            try:
                release_target.verify_length_and_hashes(release_bytes)
                release = ch.validate_release_metadata(
                    ch.parse_json_strict(release_bytes),
                    expected_version=pointer["version"],
                    expected_platform=pointer["platform"],
                    expected_source_commit=pointer["source_commit"],
                    expected_artifact_sha256=pointer["artifact"]["sha256"],
                    expected_oci_digest=pointer["oci"]["manifest_digest"],
                    expected_channel=channel,
                )
            except Exception as exc:
                raise PublicationError(f"Invalid release metadata target: {exc}") from exc
            release_metadata_sha = hashlib.sha256(release_bytes).hexdigest()
            if (
                pointer["artifact"] != release["artifact"]
                or pointer["oci"] != release["oci"]
                or pointer["compatibility"] != release["compatibility"]
                or release_metadata_sha != pointer["release_metadata_sha256"]
            ):
                raise PublicationError("Channel pointer does not match its bound release metadata")
            artifact_path = ch.artifact_target_path(release["version"], release["platform"], release["artifact"]["name"])
            artifact_target = targets_md.signed.targets.get(artifact_path)
            if artifact_target is None:
                raise PublicationError("Channel pointer references missing artifact target")
            if artifact_target.length != release["artifact"]["length"] or artifact_target.hashes.get("sha256") != release["artifact"]["sha256"]:
                raise PublicationError("Artifact target does not match release metadata")
            provenance_path = ch.package_provenance_target_path(release["version"], release["platform"])
            provenance_target = targets_md.signed.targets.get(provenance_path)
            if provenance_target is not None:
                provenance_sha = provenance_target.hashes.get("sha256")
                if not isinstance(provenance_sha, str):
                    raise PublicationError("Package provenance target is missing a SHA-256 hash")
                provenance_bytes = store.read_target_bytes(
                    channel, provenance_path, provenance_sha, max_bytes=ch.MAX_METADATA_BYTES
                )
                if provenance_bytes is None:
                    raise PublicationError("Package provenance target file is missing")
                try:
                    provenance_target.verify_length_and_hashes(provenance_bytes)
                    package_provenance = ch.validate_package_provenance(
                        ch.parse_json_strict(provenance_bytes),
                        expected_artifact_sha256=release["artifact"]["sha256"],
                        expected_release_metadata_sha256=release_metadata_sha,
                    )
                except Exception as exc:
                    raise PublicationError(f"Invalid package provenance target: {exc}") from exc
    return ChannelState(
        root_md=root_md,
        timestamp_md=timestamp_md,
        snapshot_md=snapshot_md,
        targets_md=targets_md,
        versions={
            "root": root_md.signed.version,
            "targets": targets_md.signed.version,
            "snapshot": snapshot_md.signed.version,
            "timestamp": timestamp_md.signed.version,
        },
        latest_sha=latest_sha,
        pointer=pointer,
        pointer_target=pointer_target,
        release=release,
        release_target=release_target,
        artifact_target=artifact_target,
        package_provenance=package_provenance,
    )


def _release_matches_pointer(
    pointer: Mapping[str, Any],
    release: QualifiedRelease,
    *,
    expected_release_sha256: str | None = None,
) -> bool:
    return (
        pointer.get("version") == release.version
        and pointer.get("platform") == release.platform
        and pointer.get("source_commit") == release.source_commit
        and pointer.get("artifact") == release.artifact()
        and pointer.get("oci") == release.oci()
        and pointer.get("compatibility") == release.compatibility()
        and (
            expected_release_sha256 is None
            or pointer.get("release_metadata_sha256") == expected_release_sha256
        )
    )


def _ensure_no_remote_oci_regression(state: "ChannelState | None", release: QualifiedRelease, channel: str) -> None:
    active_remote = (
        state is not None
        and state.pointer is not None
        and state.pointer.get("action") != "withdraw"
        and isinstance(state.release, dict)
        and isinstance(state.release.get("remote_oci"), dict)
    )
    if active_remote and release.remote_oci is None:
        raise PublicationError(
            f"Channel {channel} active release uses verified remote OCI metadata; "
            "publish with --oci-manifest-digest instead of legacy metadata"
        )


def _record_channel_state(output_root: Path, version: str, channel: str, action: str, sequence: int) -> None:
    with inventory.locked(output_root):
        index = inventory.read_index(output_root)
        entry = index["releases"].get(version)
        if entry is None:
            raise PublicationError(f"Release {version} disappeared from the local release index")
        raw_active = entry.get("active_channels")
        active = {item for item in raw_active if isinstance(item, str)} if isinstance(raw_active, list) else set()
        if action == "withdraw":
            active.discard(channel)
        else:
            active.add(channel)
        entry["distributed"] = True
        entry["active_channels"] = sorted(active)
        raw_sequences = entry.get("channel_sequences")
        sequences = dict(raw_sequences) if isinstance(raw_sequences, dict) else {}
        sequences[channel] = sequence
        entry["channel_sequences"] = sequences
        inventory.write_index(output_root, index)


def _result(
    *,
    action: str,
    status: str,
    dry_run: bool,
    channel: str,
    version: str,
    state: ChannelState | None,
    release: QualifiedRelease | None,
    sequence: int | None,
    pointer_sha256: str | None = None,
    writes: list[dict[str, Any]] | None = None,
    planned_operations: list[str] | None = None,
    source_channel: str | None = None,
    repository_initialized: bool = True,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "action": action,
        "status": status,
        "dry_run": dry_run,
        "channel": channel,
        "version": version,
        "sequence": sequence,
        "repository_initialized": repository_initialized,
        "targets_version": state.versions["targets"] if state is not None else None,
        "snapshot_version": state.versions["snapshot"] if state is not None else None,
        "timestamp_version": state.versions["timestamp"] if state is not None else None,
        "root_version": state.versions["root"] if state is not None else None,
        "pointer_sha256": pointer_sha256,
        "writes": writes or [],
    }
    if source_channel is not None:
        result["source_channel"] = source_channel
    if planned_operations is not None:
        result["planned_operations"] = planned_operations
    if release is not None:
        result.update(
            {
                "platform": release.platform,
                "source_commit": release.source_commit,
                "artifact": release.artifact(),
                "oci": release.oci(),
                "remote_oci": release.remote_oci,
                "compatibility": release.compatibility(),
            }
        )
        if release.remote_oci is not None and release.app_contract is not None:
            result["app_contract"] = release.app_contract
    if state is not None and state.pointer is not None and state.pointer.get("action") != "withdraw":
        result["release_metadata_sha256"] = state.pointer.get("release_metadata_sha256")
    elif release is not None:
        result["release_metadata_sha256"] = hashlib.sha256(ch.encode_json(release.release_metadata())).hexdigest()
    return result


def _historical_immutability_check(
    store: StaticRepositoryStore,
    channel: str,
    release: QualifiedRelease,
    release_path: str,
    release_sha: str,
    provenance_path: str,
    provenance_sha: str,
) -> None:
    release_hashes = store.existing_target_hashes(channel, release_path)
    if release_hashes - {release_sha}:
        raise PublicationError("Release version already exists on channel with a different immutable target")
    artifact_path = ch.artifact_target_path(release.version, release.platform, release.artifact_name)
    artifact_hashes = store.existing_target_hashes(channel, artifact_path)
    if artifact_hashes - {release.sha256}:
        raise PublicationError("Release version already exists on channel with a different immutable target")
    provenance_hashes = store.existing_target_hashes(channel, provenance_path)
    if provenance_hashes - {provenance_sha}:
        raise PublicationError("Release version already exists on channel with a different package provenance target")


def _plan_publish_operation(
    store: StaticRepositoryStore,
    release: QualifiedRelease,
    channel: str,
    action: str,
    *,
    source_channel: str | None = None,
) -> dict[str, Any]:
    state = _verify_state_chain(store, channel, require_root=False)
    release_path = ch.release_target_path(release.version, release.platform)
    artifact_path = ch.artifact_target_path(release.version, release.platform, release.artifact_name)
    provenance_path = ch.package_provenance_target_path(release.version, release.platform)
    release_doc = release.release_metadata()
    try:
        ch.validate_release_metadata(release_doc, expected_channel=channel)
    except ch.MetadataError as exc:
        raise PublicationError(f"Invalid release metadata: {exc}") from exc
    release_bytes = ch.encode_json(release_doc)
    release_sha = hashlib.sha256(release_bytes).hexdigest()
    provenance_doc = release.package_provenance(release_sha)
    provenance_bytes = ch.encode_json(provenance_doc)
    provenance_sha = hashlib.sha256(provenance_bytes).hexdigest()
    pointer_path = ch.pointer_target_path(channel)
    _ensure_no_remote_oci_regression(state, release, channel)
    if state is None:
        return _result(
            action=action,
            status="planned",
            dry_run=True,
            channel=channel,
            version=release.version,
            state=None,
            release=release,
            sequence=1,
            planned_operations=[
                "initialize-repository",
                f"put_target_stream:{artifact_path}",
                f"put_target_bytes:{release_path}",
                f"put_target_bytes:{provenance_path}",
                f"put_target_bytes:{pointer_path}",
                "write_targets:1",
                "write_snapshot:1",
                "write_timestamp:1",
            ],
            source_channel=source_channel,
            repository_initialized=False,
        )
    if (
        state.pointer is not None
        and state.pointer["action"] != "withdraw"
        and _release_matches_pointer(state.pointer, release, expected_release_sha256=release_sha)
    ):
        if state.package_provenance is not None and state.package_provenance != provenance_doc:
            raise PublicationError("Channel package provenance does not match the qualified release")
        return _result(
            action=action,
            status="unchanged",
            dry_run=True,
            channel=channel,
            version=release.version,
            state=state,
            release=release,
            sequence=state.pointer["sequence"],
            pointer_sha256=hashlib.sha256(ch.encode_json(state.pointer)).hexdigest(),
            source_channel=source_channel,
        )
    if (
        state.pointer is not None
        and state.pointer["action"] != "withdraw"
        and state.pointer.get("version") == release.version
        and state.pointer.get("platform") == release.platform
    ):
        raise PublicationError("Release version already exists on channel with a different immutable target")
    _historical_immutability_check(
        store, channel, release, release_path, release_sha, provenance_path, provenance_sha
    )
    next_sequence = 1 if state.pointer is None else state.pointer["sequence"] + 1
    if next_sequence > ch.MAX_SEQUENCE:
        raise PublicationError("Channel sequence exceeded its maximum bound")
    return _result(
        action=action,
        status="planned",
        dry_run=True,
        channel=channel,
        version=release.version,
        state=state,
        release=release,
        sequence=next_sequence,
        planned_operations=[
            f"put_target_stream:{artifact_path}",
            f"put_target_bytes:{release_path}",
            f"put_target_bytes:{provenance_path}",
            f"put_target_bytes:{pointer_path}",
            f"write_targets:{state.versions['targets'] + 1}",
            f"write_snapshot:{state.versions['snapshot'] + 1}",
            f"write_timestamp:{state.versions['timestamp'] + 1}",
        ],
        source_channel=source_channel,
    )


def _apply_publish_operation(
    store: StaticRepositoryStore,
    output_root: Path,
    release: QualifiedRelease,
    channel: str,
    action: str,
    *,
    signers: Mapping[str, Sequence[Any]],
    now_dt: datetime,
    source_channel: str | None = None,
    ttls: Mapping[str, timedelta] | None = None,
) -> dict[str, Any]:
    if not store.channel_exists(channel):
        raise PublicationError(f"TUF repository is not initialized for channel {channel!r}; run `channel init --apply` first")
    with store.lock_channel(channel):
        state = _verify_state_chain(store, channel, require_root=True)
        assert state is not None
        _ensure_no_remote_oci_regression(state, release, channel)
        release_path = ch.release_target_path(release.version, release.platform)
        artifact_path = ch.artifact_target_path(release.version, release.platform, release.artifact_name)
        provenance_path = ch.package_provenance_target_path(release.version, release.platform)
        release_doc = release.release_metadata()
        try:
            ch.validate_release_metadata(release_doc, expected_channel=channel)
        except ch.MetadataError as exc:
            raise PublicationError(f"Invalid release metadata: {exc}") from exc
        release_bytes = ch.encode_json(release_doc)
        release_sha = hashlib.sha256(release_bytes).hexdigest()
        provenance_doc = release.package_provenance(release_sha)
        provenance_bytes = ch.encode_json(provenance_doc)
        provenance_sha = hashlib.sha256(provenance_bytes).hexdigest()
        if (
            state.pointer is not None
            and state.pointer["action"] != "withdraw"
            and _release_matches_pointer(state.pointer, release, expected_release_sha256=release_sha)
        ):
            if state.package_provenance is not None and state.package_provenance != provenance_doc:
                raise PublicationError("Channel package provenance does not match the qualified release")
            _record_channel_state(output_root, release.version, channel, action, state.pointer["sequence"])
            return _result(
                action=action,
                status="unchanged",
                dry_run=False,
                channel=channel,
                version=release.version,
                state=state,
                release=release,
                sequence=state.pointer["sequence"],
                pointer_sha256=hashlib.sha256(ch.encode_json(state.pointer)).hexdigest(),
                source_channel=source_channel,
            )
        if (
            state.pointer is not None
            and state.pointer["action"] != "withdraw"
            and state.pointer.get("version") == release.version
            and state.pointer.get("platform") == release.platform
        ):
            raise PublicationError("Release version already exists on channel with a different immutable target")
        _historical_immutability_check(
            store, channel, release, release_path, release_sha, provenance_path, provenance_sha
        )
        next_sequence = 1 if state.pointer is None else state.pointer["sequence"] + 1
        if next_sequence > ch.MAX_SEQUENCE:
            raise PublicationError("Channel sequence exceeded its maximum bound")
        pointer_path = ch.pointer_target_path(channel)
        pointer_doc = ch.make_pointer(
            action=action,
            channel=channel,
            sequence=next_sequence,
            version=release.version,
            platform=release.platform,
            source_commit=release.source_commit,
            artifact=release.artifact(),
            oci=release.oci(),
            compatibility=release.compatibility(),
            release_target=release_path,
            release_metadata_sha256=release_sha,
        )
        pointer_bytes = ch.encode_json(pointer_doc)
        pointer_sha = hashlib.sha256(pointer_bytes).hexdigest()
        artifact_target = ch.TargetFile(length=release.length, hashes={"sha256": release.sha256}, path=artifact_path)
        release_target = ch.TargetFile.from_data(release_path, release_bytes)
        provenance_target = ch.TargetFile.from_data(provenance_path, provenance_bytes)
        pointer_target = ch.TargetFile.from_data(pointer_path, pointer_bytes)
        expected_latest = {
            "root": state.latest_sha.get("root"),
            "timestamp": state.latest_sha.get("timestamp"),
        }
        try:
            repo = ch.StaticTUFRepository(
                store,
                channel,
                signers,
                now=now_dt,
                expected_latest_sha=expected_latest,
                ttls=ttls,
            )
        except (PolicyError, RepositoryStateError):
            raise
        except Exception as exc:
            raise PublicationError(f"Invalid TUF repository state: {exc}") from exc
        writes: list[dict[str, Any]] = []
        try:
            result = store.put_target_stream(
                channel,
                artifact_path,
                release.zip_path,
                expected_length=release.length,
                expected_sha256=release.sha256,
                max_bytes=ch.MAX_ARTIFACT_BYTES,
            )
            writes.append({"kind": "target", "target": artifact_path, "result": result})
            result = store.put_target_bytes(channel, release_path, release_bytes)
            writes.append({"kind": "target", "target": release_path, "result": result})
            result = store.put_target_bytes(channel, provenance_path, provenance_bytes)
            writes.append({"kind": "target", "target": provenance_path, "result": result})
            result = store.put_target_bytes(channel, pointer_path, pointer_bytes)
            writes.append({"kind": "target", "target": pointer_path, "result": result})
        except ImmutableConflict as exc:
            raise PublicationError(f"Immutable target conflict: {exc}") from exc
        except CasConflict:
            raise
        except StoreError as exc:
            raise PublicationError(f"Repository target storage failed: {exc}") from exc

        try:
            with repo.edit_targets() as targets:
                targets.targets.clear()
                targets.targets[pointer_path] = pointer_target
                targets.targets[release_path] = release_target
                targets.targets[provenance_path] = provenance_target
                targets.targets[artifact_path] = artifact_target
            snapshot_changed, _ = repo.do_snapshot()
            if not snapshot_changed:
                raise PublicationError("TUF snapshot metadata did not advance")
            timestamp_changed, _ = repo.do_timestamp()
            if not timestamp_changed:
                raise PublicationError("TUF timestamp metadata did not advance")
        except (CasConflict, PublicationError, PolicyError):
            raise
        except Exception as exc:
            raise PublicationError(f"TUF metadata publication failed: {exc}") from exc

        versions = repo.metadata_versions
        for role in ("targets", "snapshot", "timestamp"):
            writes.append({"kind": "metadata", "role": role, "version": versions[role]})
        _record_channel_state(output_root, release.version, channel, action, next_sequence)
        result = _result(
            action=action,
            status="promoted" if action == "promote" else "published",
            dry_run=False,
            channel=channel,
            version=release.version,
            state=state,
            release=release,
            sequence=next_sequence,
            pointer_sha256=pointer_sha,
            writes=writes,
            source_channel=source_channel,
        )
        result["targets_version"] = versions["targets"]
        result["snapshot_version"] = versions["snapshot"]
        result["timestamp_version"] = versions["timestamp"]
        result["root_version"] = versions["root"]
        result["release_metadata_sha256"] = release_sha
        return result


def publish_release(
    output_root: Path,
    version: str,
    *,
    repository: Path | StaticRepositoryStore,
    channel: str = DEFAULT_CHANNEL,
    platform: str = DEFAULT_PLATFORM,
    signers: Mapping[str, Sequence[Any]] | None = None,
    apply: bool = False,
    now: datetime | None = None,
    oci_manifest_digest: str | None = None,
    ttls: Mapping[str, timedelta] | None = None,
    staging_upgrade_only: bool = False,
) -> dict[str, Any]:
    ch.require_tuf()
    channel = ch.require_writable_channel(channel)
    if staging_upgrade_only:
        if channel != "staging":
            raise PolicyError("--staging-upgrade-only is allowed only for the private staging channel")
        if oci_manifest_digest is None:
            raise PublicationError("--staging-upgrade-only requires schema 2 remote OCI publication (--oci-manifest-digest)")
    now_dt = _resolve_now(now)
    if staging_upgrade_only:
        release = load_qualified_release(
            output_root, version, platform=platform, staging_upgrade_only=True
        )
    else:
        release = load_qualified_release(output_root, version, platform=platform)
    if apply:
        ch._require_role_signers(signers, ("targets", "snapshot", "timestamp"))
    if oci_manifest_digest is not None:
        if release.platform != "linux/amd64" or not release.artifact_name.endswith("-online.zip"):
            raise PublicationError("Registry OCI proof requires a linux/amd64 online-dependency artifact")
        try:
            remote = registry_oci.verify_remote_oci(
                channel,
                oci_manifest_digest,
                version=release.version,
                source_commit=release.source_commit,
                expected_config=release.oci_config_identity,
            )
        except registry_oci.RegistryProofError as exc:
            raise PublicationError(f"Remote OCI proof failed: {exc}") from exc
        release = replace(release, remote_oci=remote)
    try:
        ch.validate_release_metadata(release.release_metadata(), expected_channel=channel)
    except ch.MetadataError as exc:
        raise PublicationError(f"Invalid release metadata: {exc}") from exc
    if staging_upgrade_only and release.release_metadata()["schema_version"] != 2:
        raise PublicationError("--staging-upgrade-only requires schema 2 release metadata")
    store = _as_store(repository)
    if apply:
        result = _apply_publish_operation(
            store,
            output_root,
            release,
            channel,
            "publish",
            signers=signers or {},
            now_dt=now_dt,
            ttls=ttls,
        )
    else:
        result = _plan_publish_operation(store, release, channel, "publish")
    if staging_upgrade_only:
        entry = inventory.read_index(output_root)["releases"].get(release.version)
        assert entry is not None
        qualifications = require_qualified(entry, release.version, staging_upgrade_only=True)
        result["staging_upgrade_only"] = True
        result["qualification_gate"] = "staging_upgrade_only"
        result["qualification"] = qualifications
        result["windows_qualification"] = qualifications["windows/amd64"]
    return result


def promote_release(
    output_root: Path,
    version: str,
    *,
    repository: Path | StaticRepositoryStore,
    from_channel: str = DEFAULT_CHANNEL,
    to_channel: str,
    platform: str = DEFAULT_PLATFORM,
    signers: Mapping[str, Sequence[Any]] | None = None,
    apply: bool = False,
    now: datetime | None = None,
    ttls: Mapping[str, timedelta] | None = None,
) -> dict[str, Any]:
    ch.require_tuf()
    from_channel = ch.require_writable_channel(from_channel)
    to_channel = ch.require_writable_channel(to_channel)
    if from_channel == to_channel:
        raise PolicyError("Promotion requires distinct source and target channels")
    now_dt = _resolve_now(now)
    release = load_qualified_release(output_root, version, platform=platform)
    store = _as_store(repository)
    source_state = _verify_state_chain(store, from_channel, require_root=True)
    assert source_state is not None
    if source_state.pointer is None:
        raise PublicationError(f"Source channel {from_channel} has no active immutable pointer")
    if source_state.pointer["action"] == "withdraw":
        raise PublicationError(f"Source channel {from_channel} is withdrawn")
    if isinstance(source_state.release, dict) and isinstance(source_state.release.get("remote_oci"), dict):
        raise PublicationError(
            "Source channel uses verified remote OCI metadata; publish this version independently "
            "with --oci-manifest-digest on the target channel instead of promote"
        )
    if not _release_matches_pointer(source_state.pointer, release):
        raise PublicationError("Source channel active release does not match the requested qualified release")
    if source_state.package_provenance is not None:
        release_sha = hashlib.sha256(ch.encode_json(release.release_metadata())).hexdigest()
        if source_state.package_provenance != release.package_provenance(release_sha):
            raise PublicationError("Source channel package provenance does not match the qualified release")
    artifact_path = ch.artifact_target_path(release.version, release.platform, release.artifact_name)
    if not store.target_file_exists(from_channel, artifact_path, release.sha256, release.length):
        raise PublicationError("Source channel artifact target is missing or does not match the qualified artifact")
    if apply:
        ch._require_role_signers(signers, ("targets", "snapshot", "timestamp"))
        return _apply_publish_operation(
            store,
            output_root,
            release,
            to_channel,
            "promote",
            signers=signers or {},
            now_dt=now_dt,
            source_channel=from_channel,
            ttls=ttls,
        )
    return _plan_publish_operation(store, release, to_channel, "promote", source_channel=from_channel)


def _plan_withdraw(store: StaticRepositoryStore, version: str, channel: str) -> dict[str, Any]:
    state = _verify_state_chain(store, channel, require_root=True)
    assert state is not None
    if state.pointer is None:
        raise PublicationError(f"Channel {channel} has no active release to withdraw")
    pointer = state.pointer
    if pointer["action"] == "withdraw":
        if pointer["withdrawn_version"] != version:
            raise PublicationError("Channel is already withdrawn for a different version")
        return _result(
            action="withdraw",
            status="unchanged",
            dry_run=True,
            channel=channel,
            version=version,
            state=state,
            release=None,
            sequence=pointer["sequence"],
            pointer_sha256=hashlib.sha256(ch.encode_json(pointer)).hexdigest(),
        )
    if pointer["version"] != version:
        raise PublicationError("Requested withdrawal version does not match the active channel release")
    next_sequence = pointer["sequence"] + 1
    if next_sequence > ch.MAX_SEQUENCE:
        raise PublicationError("Channel sequence exceeded its maximum bound")
    pointer_path = ch.pointer_target_path(channel)
    return _result(
        action="withdraw",
        status="planned",
        dry_run=True,
        channel=channel,
        version=version,
        state=state,
        release=None,
        sequence=next_sequence,
        planned_operations=[
            f"put_target_bytes:{pointer_path}",
            f"write_targets:{state.versions['targets'] + 1}",
            f"write_snapshot:{state.versions['snapshot'] + 1}",
            f"write_timestamp:{state.versions['timestamp'] + 1}",
        ],
    )


def withdraw_release(
    output_root: Path,
    version: str,
    *,
    repository: Path | StaticRepositoryStore,
    channel: str = DEFAULT_CHANNEL,
    signers: Mapping[str, Sequence[Any]] | None = None,
    apply: bool = False,
    now: datetime | None = None,
    ttls: Mapping[str, timedelta] | None = None,
) -> dict[str, Any]:
    ch.require_tuf()
    channel = ch.require_writable_channel(channel)
    try:
        version = inventory.version_key(version)
    except ValueError as exc:
        raise PublicationError(str(exc)) from exc
    now_dt = _resolve_now(now)
    index = inventory.read_index(output_root)
    if version not in index["releases"]:
        raise PublicationError(f"Release {version} is not present in the local release index")
    store = _as_store(repository)
    if not apply:
        return _plan_withdraw(store, version, channel)
    if not store.channel_exists(channel):
        raise PublicationError(f"TUF repository is not initialized for channel {channel!r}; run `channel init --apply` first")
    ch._require_role_signers(signers, ("targets", "snapshot", "timestamp"))
    with store.lock_channel(channel):
        state = _verify_state_chain(store, channel, require_root=True)
        assert state is not None
        if state.pointer is None:
            raise PublicationError(f"Channel {channel} has no active release to withdraw")
        pointer = state.pointer
        if pointer["action"] == "withdraw":
            if pointer["withdrawn_version"] != version:
                raise PublicationError("Channel is already withdrawn for a different version")
            _record_channel_state(output_root, version, channel, "withdraw", pointer["sequence"])
            return _result(
                action="withdraw",
                status="unchanged",
                dry_run=False,
                channel=channel,
                version=version,
                state=state,
                release=None,
                sequence=pointer["sequence"],
                pointer_sha256=hashlib.sha256(ch.encode_json(pointer)).hexdigest(),
            )
        if pointer["version"] != version:
            raise PublicationError("Requested withdrawal version does not match the active channel release")
        next_sequence = pointer["sequence"] + 1
        if next_sequence > ch.MAX_SEQUENCE:
            raise PublicationError("Channel sequence exceeded its maximum bound")
        pointer_path = ch.pointer_target_path(channel)
        pointer_doc = ch.make_pointer(
            action="withdraw",
            channel=channel,
            sequence=next_sequence,
            withdrawn_version=version,
        )
        pointer_bytes = ch.encode_json(pointer_doc)
        pointer_sha = hashlib.sha256(pointer_bytes).hexdigest()
        pointer_target = ch.TargetFile.from_data(pointer_path, pointer_bytes)
        expected_latest = {
            "root": state.latest_sha.get("root"),
            "timestamp": state.latest_sha.get("timestamp"),
        }
        try:
            repo = ch.StaticTUFRepository(
                store,
                channel,
                signers or {},
                now=now_dt,
                expected_latest_sha=expected_latest,
                ttls=ttls,
            )
        except (PolicyError, RepositoryStateError):
            raise
        except Exception as exc:
            raise PublicationError(f"Invalid TUF repository state: {exc}") from exc
        try:
            result = store.put_target_bytes(channel, pointer_path, pointer_bytes)
        except ImmutableConflict as exc:
            raise PublicationError(f"Immutable target conflict: {exc}") from exc
        except StoreError as exc:
            raise PublicationError(f"Repository target storage failed: {exc}") from exc
        writes = [{"kind": "target", "target": pointer_path, "result": result}]
        try:
            with repo.edit_targets() as targets:
                targets.targets.clear()
                targets.targets[pointer_path] = pointer_target
            snapshot_changed, _ = repo.do_snapshot()
            if not snapshot_changed:
                raise PublicationError("TUF snapshot metadata did not advance")
            timestamp_changed, _ = repo.do_timestamp()
            if not timestamp_changed:
                raise PublicationError("TUF timestamp metadata did not advance")
        except (CasConflict, PublicationError, PolicyError):
            raise
        except Exception as exc:
            raise PublicationError(f"TUF metadata withdrawal failed: {exc}") from exc
        versions = repo.metadata_versions
        for role in ("targets", "snapshot", "timestamp"):
            writes.append({"kind": "metadata", "role": role, "version": versions[role]})
        _record_channel_state(output_root, version, channel, "withdraw", next_sequence)
        result = _result(
            action="withdraw",
            status="withdrawn",
            dry_run=False,
            channel=channel,
            version=version,
            state=state,
            release=None,
            sequence=next_sequence,
            pointer_sha256=pointer_sha,
            writes=writes,
        )
        result["targets_version"] = versions["targets"]
        result["snapshot_version"] = versions["snapshot"]
        result["timestamp_version"] = versions["timestamp"]
        result["root_version"] = versions["root"]
        return result


REFRESH_ROLES = ("targets", "snapshot", "timestamp")


def _normalize_refresh_roles(roles: Sequence[str] | None) -> list[str]:
    requested = set(roles if roles else ("timestamp",))
    unknown = requested - set(REFRESH_ROLES)
    if unknown:
        raise PolicyError(f"Unsupported refresh role: {sorted(unknown)[0]!r}")
    if "targets" in requested:
        requested.update({"snapshot", "timestamp"})
    elif "snapshot" in requested:
        requested.add("timestamp")
    if not requested:
        raise PolicyError("At least one metadata role must be refreshed")
    return [role for role in REFRESH_ROLES if role in requested]


def _state_expiries(state: ChannelState) -> dict[str, str]:
    return {
        "root": ch.format_utc(state.root_md.signed.expires),
        "targets": ch.format_utc(state.targets_md.signed.expires),
        "snapshot": ch.format_utc(state.snapshot_md.signed.expires),
        "timestamp": ch.format_utc(state.timestamp_md.signed.expires),
    }


def refresh_channel_metadata(
    repository: Path | StaticRepositoryStore,
    channel: str = DEFAULT_CHANNEL,
    *,
    signers: Mapping[str, Sequence[Any]] | None = None,
    apply: bool = False,
    now: datetime | None = None,
    roles: Sequence[str] | None = None,
    ttls: Mapping[str, timedelta] | None = None,
) -> dict[str, Any]:
    """Re-sign the requested metadata roles (and their dependents) at the current target set."""
    ch.require_tuf()
    channel = ch.require_writable_channel(channel)
    now_dt = _resolve_now(now)
    ttl_values = ch._validate_ttls(ttls)
    refresh_roles = _normalize_refresh_roles(roles)
    store = _as_store(repository)
    if not store.channel_exists(channel):
        raise PublicationError(f"TUF repository is not initialized for channel {channel!r}; run `channel init --apply` first")
    if apply:
        ch._require_role_signers(signers, REFRESH_ROLES)
    planned_state = _verify_state_chain(store, channel, require_root=True)
    if planned_state is None:
        raise PublicationError(f"TUF repository is not initialized for channel {channel!r}; run `channel init --apply` first")
    planned_versions = dict(planned_state.versions)
    for role in refresh_roles:
        planned_versions[role] = planned_state.versions[role] + 1
    planned_expiries = _state_expiries(planned_state)
    for role in refresh_roles:
        planned_expiries[role] = ch.format_utc(now_dt + ttl_values[role])
    planned_operations = [f"write_{role}:{planned_versions[role]}" for role in refresh_roles]
    if not apply:
        return {
            "action": "refresh",
            "status": "planned",
            "dry_run": True,
            "channel": channel,
            "repository": str(store.root),
            "roles": refresh_roles,
            "version": None,
            "metadata_versions": {role: planned_versions[role] for role in ("root", "targets", "snapshot", "timestamp")},
            "root_version": planned_versions["root"],
            "targets_version": planned_versions["targets"],
            "snapshot_version": planned_versions["snapshot"],
            "timestamp_version": planned_versions["timestamp"],
            "expiries": planned_expiries,
            "planned_operations": planned_operations,
            "writes": [],
        }
    with store.lock_channel(channel):
        state = _verify_state_chain(store, channel, require_root=True)
        if state is None:
            raise PublicationError(f"TUF repository is not initialized for channel {channel!r}; run `channel init --apply` first")
        if state.versions != planned_state.versions or state.latest_sha.get("timestamp") != planned_state.latest_sha.get("timestamp"):
            raise CasConflict("TUF repository metadata changed before refresh")
        expected_latest = {
            "root": state.latest_sha.get("root"),
            "timestamp": state.latest_sha.get("timestamp"),
        }
        try:
            repo = ch.StaticTUFRepository(
                store,
                channel,
                signers or {},
                now=now_dt,
                expected_latest_sha=expected_latest,
                ttls=ttls,
            )
        except (PolicyError, RepositoryStateError, CasConflict):
            raise
        except Exception as exc:
            raise PublicationError(f"Invalid TUF repository state: {exc}") from exc
        writes: list[dict[str, Any]] = []
        try:
            if "targets" in refresh_roles:
                targets_md = repo.open(ch.Targets.type)
                repo.close(ch.Targets.type, targets_md)
            if "snapshot" in refresh_roles:
                snapshot_md = repo.open(ch.Snapshot.type)
                snapshot_md.signed.meta["targets.json"] = repo.targets_infos["targets.json"]
                repo.close(ch.Snapshot.type, snapshot_md)
            if "timestamp" in refresh_roles:
                timestamp_md = repo.open(ch.Timestamp.type)
                timestamp_md.signed.snapshot_meta = repo.snapshot_info
                repo.close(ch.Timestamp.type, timestamp_md)
        except (CasConflict, PublicationError, PolicyError):
            raise
        except Exception as exc:
            raise PublicationError(f"TUF metadata refresh failed: {exc}") from exc
        versions = repo.metadata_versions
        for role in refresh_roles:
            writes.append({"kind": "metadata", "role": role, "version": versions[role]})
        verified = _verify_state_chain(store, channel, require_root=True)
        if verified is None or verified.versions != {
            "root": state.versions["root"],
            "targets": versions["targets"],
            "snapshot": versions["snapshot"],
            "timestamp": versions["timestamp"],
        }:
            raise PublicationError("Refreshed TUF metadata did not verify coherently")
        expiries = _state_expiries(verified)
        return {
            "action": "refresh",
            "status": "refreshed",
            "dry_run": False,
            "channel": channel,
            "repository": str(store.root),
            "roles": refresh_roles,
            "version": None,
            "metadata_versions": {role: versions[role] for role in ("root", "targets", "snapshot", "timestamp")},
            "root_version": versions["root"],
            "targets_version": versions["targets"],
            "snapshot_version": versions["snapshot"],
            "timestamp_version": versions["timestamp"],
            "expiries": expiries,
            "writes": writes,
        }
