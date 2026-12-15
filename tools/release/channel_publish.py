"""Staging/channel publish, promote and withdraw orchestration over a pluggable transport."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import channel as cm
from . import inventory, packaging
from .channel_store import ChannelTransport, PointerState

DEFAULT_CHANNEL = "staging"
DEFAULT_PLATFORM = "linux/amd64"
DEFAULT_REPOSITORY_NAME = "channel-repository"
DEFAULT_MINIMUM_AGENT = "1.0.0"
DEFAULT_MINIMUM_CONFIG_SCHEMA = 1
RELEASE_METADATA_TTL = timedelta(days=30)
CHANNEL_METADATA_TTL = timedelta(days=14)
REQUIRED_QUALIFICATIONS = {
    "linux/amd64": "linux",
    "windows/amd64": "windows",
}


class PublicationError(RuntimeError):
    """Publication or repository integrity failure."""


class PolicyError(PublicationError):
    """Publication policy refusal (channel, qualification, opt-in)."""


class QualificationError(PolicyError):
    """Required platform qualification is missing or not PASS."""


@dataclass(frozen=True)
class QualifiedRelease:
    version: str
    platform: str
    source_commit: str
    zip_path: Path
    artifact_name: str
    data: bytes
    sha256: str
    length: int
    oci_reference: str
    oci_digest: str
    minimum_agent: str
    minimum_config_schema: int

    def artifact(self) -> dict[str, Any]:
        return {"name": self.artifact_name, "length": self.length, "sha256": self.sha256}

    def oci(self) -> dict[str, str]:
        return {"reference": self.oci_reference, "digest": self.oci_digest}

    def compatibility(self) -> dict[str, Any]:
        return {"minimum_agent": self.minimum_agent, "minimum_config_schema": self.minimum_config_schema}

    def target(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "source_commit": self.source_commit,
            "platform": self.platform,
            "artifact": self.artifact(),
            "oci": self.oci(),
            "compatibility": self.compatibility(),
        }


def _resolve_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise PublicationError("now must be a timezone-aware datetime")
    return now.astimezone(timezone.utc)


def _require_channel(channel: str, *, allow_stable: bool) -> str:
    if channel not in cm.CHANNELS:
        raise PolicyError(f"Unsupported channel: {channel!r}")
    if channel == "stable" and not allow_stable:
        raise PolicyError("Stable channel publication requires explicit allow_stable opt-in")
    return channel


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


def require_qualified(entry: Mapping[str, Any], version: str) -> None:
    state = entry.get("state")
    if state != "qualified":
        raise QualificationError(f"Release {version} is not qualified (state={state!r}); candidate releases cannot be published")
    for platform in REQUIRED_QUALIFICATIONS:
        status = _qualification_status(entry, platform)
        if status != "PASS":
            raise QualificationError(
                f"Release {version} is not qualified for required platform {platform}: {status or 'MISSING'}"
            )


def load_qualified_release(output_root: Path, version: str, *, platform: str = DEFAULT_PLATFORM) -> QualifiedRelease:
    version = inventory.version_key(version)
    if platform not in cm.PLATFORMS:
        raise PublicationError(f"Unsupported platform: {platform!r}")
    index = inventory.read_index(output_root)
    entry = index["releases"].get(version)
    if entry is None:
        raise PublicationError(f"Release {version} is not present in the local release index")
    require_qualified(entry, version)
    qualified = output_root / "qualified"
    if qualified.is_symlink():
        raise PublicationError("Qualified release directory must not be a symlink")
    release_dir = qualified / version
    if release_dir.is_symlink() or not release_dir.is_dir():
        raise PublicationError(f"Qualified release directory is missing or unsafe for {version}")
    artifact_name = f"FactoriX-{version}-{platform.replace('/', '-')}-offline.zip"
    zip_path = release_dir / artifact_name
    if zip_path.is_symlink() or not zip_path.is_file():
        raise PublicationError(f"Qualified artifact is missing or unsafe: {artifact_name}")
    sidecar = zip_path.with_suffix(zip_path.suffix + ".sha256")
    if sidecar.is_symlink() or not sidecar.is_file():
        raise PublicationError(f"Qualified artifact is missing its adjacent checksum: {sidecar.name}")
    try:
        data = zip_path.read_bytes()
    except OSError as exc:
        raise PublicationError(f"Unable to read qualified artifact: {artifact_name}") from exc
    if not data or len(data) > cm.MAX_ARTIFACT_BYTES:
        raise PublicationError("Qualified artifact is empty or exceeds its size bound")
    try:
        manifest = packaging.verify(zip_path)
    except Exception as exc:
        raise PublicationError(f"Exact offline ZIP verification failed for {artifact_name}: {exc}") from exc
    source_commit = manifest.get("source_commit")
    if not isinstance(source_commit, str) or not cm.COMMIT_RE.fullmatch(source_commit):
        raise PublicationError("Release manifest has an invalid source commit")
    if manifest.get("version") != version:
        raise PublicationError("Release manifest version does not match the qualified version")
    if entry.get("source_commit") != source_commit:
        raise PublicationError("Release index source commit does not match the verified manifest")
    observed_sha = hashlib.sha256(data).hexdigest()
    if entry.get("sha256") != observed_sha:
        raise PublicationError("Release index artifact digest does not match the qualified artifact")
    images = manifest.get("images")
    app = images.get("app") if isinstance(images, dict) else None
    if not isinstance(app, dict):
        raise PublicationError("Release manifest is missing app image identity")
    oci_reference = app.get("alias")
    oci_digest = app.get("manifest_digest")
    if not isinstance(oci_reference, str) or not cm.OCI_REF_RE.fullmatch(oci_reference):
        raise PublicationError("Release manifest has an invalid OCI reference")
    if not isinstance(oci_digest, str) or not cm.OCI_DIGEST_RE.fullmatch(oci_digest):
        raise PublicationError("Release manifest is missing a valid OCI manifest digest")
    raw_compat = entry.get("compatibility")
    if raw_compat is None:
        compatibility = {
            "minimum_agent": DEFAULT_MINIMUM_AGENT,
            "minimum_config_schema": DEFAULT_MINIMUM_CONFIG_SCHEMA,
        }
    else:
        try:
            compatibility = cm.validate_compatibility(raw_compat)
        except cm.MetadataError as exc:
            raise PublicationError(f"Release index compatibility metadata is invalid: {exc}") from exc
    return QualifiedRelease(
        version=version,
        platform=platform,
        source_commit=source_commit,
        zip_path=zip_path,
        artifact_name=artifact_name,
        data=data,
        sha256=observed_sha,
        length=len(data),
        oci_reference=oci_reference,
        oci_digest=oci_digest,
        minimum_agent=compatibility["minimum_agent"],
        minimum_config_schema=compatibility["minimum_config_schema"],
    )


def _payload_matches_release(payload: Mapping[str, Any], release: QualifiedRelease) -> bool:
    if payload.get("kind") == "channel" and payload.get("action") == "withdraw":
        return False
    return (
        payload.get("product") == cm.PRODUCT
        and payload.get("version") == release.version
        and payload.get("platform") == release.platform
        and payload.get("source_commit") == release.source_commit
        and payload.get("artifact") == release.artifact()
        and payload.get("oci") == release.oci()
        and payload.get("compatibility") == release.compatibility()
    )


def _read_pointer(
    transport: ChannelTransport,
    channel: str,
    keyring: cm.Keyring,
    now: datetime,
) -> tuple[PointerState | None, cm.VerifiedDocument | None]:
    state = transport.read_pointer(channel)
    if state is None:
        return None, None
    document = cm.verify_signed_document(
        state.data,
        keyring=keyring,
        now=now,
        expected_kind="channel",
        expected_channel=channel,
    )
    if state.revision != hashlib.sha256(state.data).hexdigest():
        raise PublicationError("Channel transport returned an inconsistent pointer revision")
    return state, document


def _merged_revoked(current: cm.VerifiedDocument | None, extras: Iterable[str]) -> list[str]:
    revoked: set[str] = set()
    if current is not None:
        policy = current.payload.get("key_policy")
        if policy:
            revoked.update(policy["revoked_key_ids"])
    for key_id in extras or ():
        revoked.add(cm.validate_key_id(key_id, "revoked key id"))
    return sorted(revoked)


def _policy(current: cm.VerifiedDocument | None, signing_key_id: str | None, revoked: list[str]) -> dict[str, Any]:
    previous_key_id = None
    if current is not None and signing_key_id is not None and signing_key_id != current.key_id:
        previous_key_id = current.key_id
    return cm.make_key_policy(previous_key_id=previous_key_id, revoked_key_ids=revoked)


def _artifact_key(sha256: str) -> str:
    return f"artifacts/sha256/{sha256}"


def _oci_manifest_key(oci_digest: str) -> str:
    return f"oci/manifests/sha256/{oci_digest.split(':', 1)[1]}.json"


def _oci_tag_key(reference: str) -> str:
    return f"oci/tags/sha256/{hashlib.sha256(reference.encode('utf-8')).hexdigest()}.json"


def _version_record_key(channel: str, version: str, platform: str) -> str:
    return f"releases/by-version/{channel}/{version}/{platform.replace('/', '-')}.json"


def _release_metadata_key(sha256: str) -> str:
    return f"releases/metadata/sha256/{sha256}.json"


def _channel_metadata_key(channel: str, sha256: str) -> str:
    return f"channels/{channel}/metadata/sha256/{sha256}.json"


def _oci_manifest_bytes(release: QualifiedRelease) -> bytes:
    return cm.canonical_json_bytes(
        {
            "schema_version": 1,
            "digest": release.oci_digest,
            "reference": release.oci_reference,
            "platform": release.platform,
            "version": release.version,
            "source_commit": release.source_commit,
            "artifact_sha256": release.sha256,
        }
    )


def _oci_tag_bytes(release: QualifiedRelease) -> bytes:
    return cm.canonical_json_bytes(
        {
            "schema_version": 1,
            "reference": release.oci_reference,
            "digest": release.oci_digest,
        }
    )


def _version_record_bytes(release: QualifiedRelease, channel: str) -> bytes:
    return cm.canonical_json_bytes(
        {
            "schema_version": 1,
            "channel": channel,
            "version": release.version,
            "platform": release.platform,
            "source_commit": release.source_commit,
            "artifact": release.artifact(),
            "oci": release.oci(),
            "compatibility": release.compatibility(),
        }
    )


def _verify_repository_pair(
    transport: ChannelTransport,
    keyring: cm.Keyring,
    now: datetime,
    state: PointerState,
    document: cm.VerifiedDocument,
) -> None:
    payload = document.payload
    if payload["action"] == "withdraw":
        return
    release_raw = transport.get_immutable(_release_metadata_key(payload["release_metadata_sha256"]))
    if release_raw is None:
        raise PublicationError("Channel pointer references missing signed release metadata")
    cm.verify_release_pair(
        state.data,
        release_raw,
        keyring=keyring,
        now=now,
        expected_channel=payload["channel"],
        expected_version=payload["version"],
        expected_platform=payload["platform"],
        expected_artifact_sha256=payload["artifact"]["sha256"],
    )
    artifact_raw = transport.get_immutable(_artifact_key(payload["artifact"]["sha256"]))
    if artifact_raw is None:
        raise PublicationError("Channel pointer references a missing immutable artifact")
    cm.verify_artifact_bytes(artifact_raw, payload)
    manifest_raw = transport.get_immutable(_oci_manifest_key(payload["oci"]["digest"]))
    if manifest_raw is None:
        raise PublicationError("Channel pointer references a missing OCI manifest record")
    tag_raw = transport.get_immutable(_oci_tag_key(payload["oci"]["reference"]))
    if tag_raw is None:
        raise PublicationError("Channel pointer references a missing OCI tag record")
    manifest = cm.parse_json_strict(manifest_raw, require_canonical=True, max_bytes=64 * 1024)
    tag = cm.parse_json_strict(tag_raw, require_canonical=True, max_bytes=64 * 1024)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or manifest.get("digest") != payload["oci"]["digest"] or manifest.get("reference") != payload["oci"]["reference"]:
        raise PublicationError("OCI manifest record does not match channel metadata")
    if not isinstance(tag, dict) or tag.get("schema_version") != 1 or tag.get("digest") != payload["oci"]["digest"] or tag.get("reference") != payload["oci"]["reference"]:
        raise PublicationError("OCI tag record does not match channel metadata")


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
            entry["distributed"] = True
        else:
            active.add(channel)
            entry["distributed"] = True
        entry["active_channels"] = sorted(active)
        raw_sequences = entry.get("channel_sequences")
        sequences = dict(raw_sequences) if isinstance(raw_sequences, dict) else {}
        sequences[channel] = sequence
        entry["channel_sequences"] = sequences
        inventory.write_index(output_root, index)


def _immutable_bundle_plan(release: QualifiedRelease, channel: str) -> list[str]:
    return [
        _artifact_key(release.sha256),
        _oci_manifest_key(release.oci_digest),
        _oci_tag_key(release.oci_reference),
        _version_record_key(channel, release.version, release.platform),
        "signed-release-metadata",
        "signed-channel-metadata",
        f"pointer:channels/{channel}/pointer.json",
    ]


def _put_bundle(
    transport: ChannelTransport,
    release: QualifiedRelease,
    channel: str,
    release_bytes: bytes,
    channel_bytes: bytes,
) -> list[dict[str, str]]:
    release_sha = hashlib.sha256(release_bytes).hexdigest()
    channel_sha = hashlib.sha256(channel_bytes).hexdigest()
    writes = [
        (_artifact_key(release.sha256), release.data),
        (_oci_manifest_key(release.oci_digest), _oci_manifest_bytes(release)),
        (_oci_tag_key(release.oci_reference), _oci_tag_bytes(release)),
        (_version_record_key(channel, release.version, release.platform), _version_record_bytes(release, channel)),
        (_release_metadata_key(release_sha), release_bytes),
        (_channel_metadata_key(channel, channel_sha), channel_bytes),
    ]
    outcomes = []
    for key, data in writes:
        result = transport.put_immutable(key, data)
        outcomes.append({"key": key, "result": result})
    return outcomes


def _require_signing_inputs(signing_key: Any, key_id: str | None) -> str:
    if signing_key is None or not key_id:
        raise PublicationError("Signing key and key id are required to apply publication changes")
    return cm.validate_key_id(key_id)


def _base_result(
    *,
    action: str,
    status: str,
    dry_run: bool,
    channel: str,
    version: str,
    sequence: int | None,
    release: QualifiedRelease | None = None,
    writes: list[dict[str, str]] | None = None,
    pointer_revision: str | None = None,
    release_metadata_sha256: str | None = None,
    channel_metadata_sha256: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "action": action,
        "status": status,
        "dry_run": dry_run,
        "channel": channel,
        "version": version,
        "sequence": sequence,
        "pointer_revision": pointer_revision,
        "release_metadata_sha256": release_metadata_sha256,
        "channel_metadata_sha256": channel_metadata_sha256,
        "writes": writes or [],
    }
    if release is not None:
        result.update(
            {
                "platform": release.platform,
                "source_commit": release.source_commit,
                "artifact": release.artifact(),
                "oci": release.oci(),
                "compatibility": release.compatibility(),
            }
        )
    return result


def publish_release(
    output_root: Path,
    version: str,
    *,
    transport: ChannelTransport,
    keyring: cm.Keyring,
    signing_key: Any = None,
    key_id: str | None = None,
    channel: str = DEFAULT_CHANNEL,
    platform: str = DEFAULT_PLATFORM,
    apply: bool = False,
    allow_stable: bool = False,
    now: datetime | None = None,
    revoked_key_ids: Iterable[str] = (),
) -> dict[str, Any]:
    _require_channel(channel, allow_stable=allow_stable)
    now_dt = _resolve_now(now)
    release = load_qualified_release(output_root, version, platform=platform)
    state, current = _read_pointer(transport, channel, keyring, now_dt)

    if current is not None:
        payload = current.payload
        if payload["action"] != "withdraw" and _payload_matches_release(payload, release):
            assert state is not None
            _verify_repository_pair(transport, keyring, now_dt, state, current)
            if apply:
                _record_channel_state(output_root, release.version, channel, "publish", payload["sequence"])
            return _base_result(
                action="publish",
                status="unchanged",
                dry_run=not apply,
                channel=channel,
                version=release.version,
                sequence=payload["sequence"],
                release=release,
                pointer_revision=state.revision,
                release_metadata_sha256=payload["release_metadata_sha256"],
                channel_metadata_sha256=current.sha256,
            )
        if payload["action"] != "withdraw" and payload["version"] == release.version and payload["platform"] == release.platform:
            raise PublicationError("Release version already exists on channel with a different immutable target")

    next_sequence = 1 if current is None else current.payload["sequence"] + 1
    if next_sequence > cm.MAX_SEQUENCE:
        raise PublicationError("Channel sequence exceeded its maximum bound")
    revoked = _merged_revoked(current, revoked_key_ids)
    if apply:
        validated_key_id = _require_signing_inputs(signing_key, key_id)
        policy = _policy(current, validated_key_id, revoked)
        release_payload = cm.make_release_payload(
            version=release.version,
            channel=channel,
            sequence=next_sequence,
            source_commit=release.source_commit,
            platform=release.platform,
            artifact_name=release.artifact_name,
            artifact_length=release.length,
            artifact_sha256=release.sha256,
            oci_reference=release.oci_reference,
            oci_digest=release.oci_digest,
            minimum_agent=release.minimum_agent,
            minimum_config_schema=release.minimum_config_schema,
            issued_at=now_dt,
            expires_at=now_dt + RELEASE_METADATA_TTL,
            key_policy=policy,
        )
        release_bytes = cm.sign_payload(release_payload, signing_key, validated_key_id, keyring=keyring)
        channel_payload = cm.make_channel_payload(
            action="publish",
            channel=channel,
            sequence=next_sequence,
            issued_at=now_dt,
            expires_at=now_dt + CHANNEL_METADATA_TTL,
            release_target=cm.target_from_release(release_payload),
            release_metadata_sha256=hashlib.sha256(release_bytes).hexdigest(),
            key_policy=policy,
        )
        channel_bytes = cm.sign_payload(channel_payload, signing_key, validated_key_id, keyring=keyring)
        _, checked_release = cm.verify_release_pair(
            channel_bytes,
            release_bytes,
            keyring=keyring,
            now=now_dt,
            expected_channel=channel,
            expected_version=release.version,
            expected_platform=release.platform,
            expected_artifact_sha256=release.sha256,
            expected_oci_digest=release.oci_digest,
            previous_channel=state.data if state is not None else None,
        )
        assert checked_release is not None
        cm.verify_artifact_bytes(release.data, checked_release.payload)
        writes = _put_bundle(transport, release, channel, release_bytes, channel_bytes)
        expected_revision = state.revision if state is not None else None
        new_revision = transport.cas_pointer(channel, expected_revision, channel_bytes)
        _record_channel_state(output_root, release.version, channel, "publish", next_sequence)
        return _base_result(
            action="publish",
            status="published",
            dry_run=False,
            channel=channel,
            version=release.version,
            sequence=next_sequence,
            release=release,
            writes=writes,
            pointer_revision=new_revision,
            release_metadata_sha256=hashlib.sha256(release_bytes).hexdigest(),
            channel_metadata_sha256=hashlib.sha256(channel_bytes).hexdigest(),
        )

    policy = _policy(current, key_id, revoked)
    _ = policy  # planned policy is recomputed with the validated key on apply
    return {
        **_base_result(
            action="publish",
            status="planned",
            dry_run=True,
            channel=channel,
            version=release.version,
            sequence=next_sequence,
            release=release,
        ),
        "planned_operations": _immutable_bundle_plan(release, channel),
    }


def promote_release(
    output_root: Path,
    version: str,
    *,
    transport: ChannelTransport,
    keyring: cm.Keyring,
    signing_key: Any = None,
    key_id: str | None = None,
    from_channel: str = DEFAULT_CHANNEL,
    to_channel: str,
    platform: str = DEFAULT_PLATFORM,
    apply: bool = False,
    allow_stable: bool = False,
    now: datetime | None = None,
    revoked_key_ids: Iterable[str] = (),
) -> dict[str, Any]:
    if from_channel not in cm.CHANNELS or to_channel not in cm.CHANNELS:
        raise PolicyError("Source and target channels must be known channels")
    if from_channel == to_channel:
        raise PolicyError("Promotion requires distinct source and target channels")
    _require_channel(to_channel, allow_stable=allow_stable)
    now_dt = _resolve_now(now)
    release = load_qualified_release(output_root, version, platform=platform)

    source_state, source_doc = _read_pointer(transport, from_channel, keyring, now_dt)
    if source_state is None or source_doc is None:
        raise PublicationError(f"Source channel {from_channel} has no active immutable pointer")
    if source_doc.payload["action"] == "withdraw":
        raise PublicationError(f"Source channel {from_channel} is withdrawn")
    if not _payload_matches_release(source_doc.payload, release):
        raise PublicationError("Source channel active release does not match the requested qualified release")
    _verify_repository_pair(transport, keyring, now_dt, source_state, source_doc)

    target_state, target_doc = _read_pointer(transport, to_channel, keyring, now_dt)
    if target_doc is not None:
        payload = target_doc.payload
        if payload["action"] != "withdraw" and _payload_matches_release(payload, release):
            assert target_state is not None
            _verify_repository_pair(transport, keyring, now_dt, target_state, target_doc)
            if apply:
                _record_channel_state(output_root, release.version, to_channel, "promote", payload["sequence"])
            return _base_result(
                action="promote",
                status="unchanged",
                dry_run=not apply,
                channel=to_channel,
                version=release.version,
                sequence=payload["sequence"],
                release=release,
                pointer_revision=target_state.revision,
                release_metadata_sha256=payload["release_metadata_sha256"],
                channel_metadata_sha256=target_doc.sha256,
            )
        if payload["action"] != "withdraw" and payload["version"] == release.version and payload["platform"] == release.platform:
            raise PublicationError("Target channel already has this version with a different immutable target")

    next_sequence = 1 if target_doc is None else target_doc.payload["sequence"] + 1
    if next_sequence > cm.MAX_SEQUENCE:
        raise PublicationError("Target channel sequence exceeded its maximum bound")
    revoked = _merged_revoked(target_doc, revoked_key_ids)
    if apply:
        validated_key_id = _require_signing_inputs(signing_key, key_id)
        policy = _policy(target_doc, validated_key_id, revoked)
        release_payload = cm.make_release_payload(
            version=release.version,
            channel=to_channel,
            sequence=next_sequence,
            source_commit=release.source_commit,
            platform=release.platform,
            artifact_name=release.artifact_name,
            artifact_length=release.length,
            artifact_sha256=release.sha256,
            oci_reference=release.oci_reference,
            oci_digest=release.oci_digest,
            minimum_agent=release.minimum_agent,
            minimum_config_schema=release.minimum_config_schema,
            issued_at=now_dt,
            expires_at=now_dt + RELEASE_METADATA_TTL,
            key_policy=policy,
        )
        release_bytes = cm.sign_payload(release_payload, signing_key, validated_key_id, keyring=keyring)
        channel_payload = cm.make_channel_payload(
            action="promote",
            channel=to_channel,
            sequence=next_sequence,
            issued_at=now_dt,
            expires_at=now_dt + CHANNEL_METADATA_TTL,
            release_target=cm.target_from_release(release_payload),
            release_metadata_sha256=hashlib.sha256(release_bytes).hexdigest(),
            key_policy=policy,
        )
        channel_bytes = cm.sign_payload(channel_payload, signing_key, validated_key_id, keyring=keyring)
        _, checked_release = cm.verify_release_pair(
            channel_bytes,
            release_bytes,
            keyring=keyring,
            now=now_dt,
            expected_channel=to_channel,
            expected_version=release.version,
            expected_platform=release.platform,
            expected_artifact_sha256=release.sha256,
            expected_oci_digest=release.oci_digest,
            previous_channel=target_state.data if target_state is not None else None,
        )
        assert checked_release is not None
        cm.verify_artifact_bytes(release.data, checked_release.payload)
        writes = _put_bundle(transport, release, to_channel, release_bytes, channel_bytes)
        expected_revision = target_state.revision if target_state is not None else None
        new_revision = transport.cas_pointer(to_channel, expected_revision, channel_bytes)
        _record_channel_state(output_root, release.version, to_channel, "promote", next_sequence)
        return _base_result(
            action="promote",
            status="promoted",
            dry_run=False,
            channel=to_channel,
            version=release.version,
            sequence=next_sequence,
            release=release,
            writes=writes,
            pointer_revision=new_revision,
            release_metadata_sha256=hashlib.sha256(release_bytes).hexdigest(),
            channel_metadata_sha256=hashlib.sha256(channel_bytes).hexdigest(),
        )

    _ = _policy(target_doc, key_id, revoked)
    return {
        **_base_result(
            action="promote",
            status="planned",
            dry_run=True,
            channel=to_channel,
            version=release.version,
            sequence=next_sequence,
            release=release,
        ),
        "source_channel": from_channel,
        "planned_operations": _immutable_bundle_plan(release, to_channel),
    }


def withdraw_release(
    output_root: Path,
    version: str,
    *,
    transport: ChannelTransport,
    keyring: cm.Keyring,
    signing_key: Any = None,
    key_id: str | None = None,
    channel: str = DEFAULT_CHANNEL,
    apply: bool = False,
    allow_stable: bool = False,
    now: datetime | None = None,
    revoked_key_ids: Iterable[str] = (),
) -> dict[str, Any]:
    _require_channel(channel, allow_stable=allow_stable)
    version = inventory.version_key(version)
    now_dt = _resolve_now(now)
    index = inventory.read_index(output_root)
    if version not in index["releases"]:
        raise PublicationError(f"Release {version} is not present in the local release index")
    state, current = _read_pointer(transport, channel, keyring, now_dt)
    if state is None or current is None:
        raise PublicationError(f"Channel {channel} has no active release to withdraw")
    payload = current.payload
    if payload["action"] == "withdraw":
        if payload["withdrawn_version"] != version:
            raise PublicationError("Channel is already withdrawn for a different version")
        if apply:
            _record_channel_state(output_root, version, channel, "withdraw", payload["sequence"])
        return _base_result(
            action="withdraw",
            status="unchanged",
            dry_run=not apply,
            channel=channel,
            version=version,
            sequence=payload["sequence"],
            pointer_revision=state.revision,
            channel_metadata_sha256=current.sha256,
        )
    if payload["version"] != version:
        raise PublicationError("Requested withdrawal version does not match the active channel release")
    next_sequence = payload["sequence"] + 1
    if next_sequence > cm.MAX_SEQUENCE:
        raise PublicationError("Channel sequence exceeded its maximum bound")
    revoked = _merged_revoked(current, revoked_key_ids)
    if apply:
        validated_key_id = _require_signing_inputs(signing_key, key_id)
        policy = _policy(current, validated_key_id, revoked)
        channel_payload = cm.make_channel_payload(
            action="withdraw",
            channel=channel,
            sequence=next_sequence,
            issued_at=now_dt,
            expires_at=now_dt + CHANNEL_METADATA_TTL,
            release_target=None,
            withdrawn_version=version,
            release_metadata_sha256=None,
            key_policy=policy,
        )
        channel_bytes = cm.sign_payload(channel_payload, signing_key, validated_key_id, keyring=keyring)
        cm.verify_signed_document(
            channel_bytes,
            keyring=keyring,
            now=now_dt,
            expected_kind="channel",
            expected_channel=channel,
            expected_version=version,
            previous=state.data,
        )
        snapshot_key = _channel_metadata_key(channel, hashlib.sha256(channel_bytes).hexdigest())
        write_result = transport.put_immutable(snapshot_key, channel_bytes)
        new_revision = transport.cas_pointer(channel, state.revision, channel_bytes)
        _record_channel_state(output_root, version, channel, "withdraw", next_sequence)
        return _base_result(
            action="withdraw",
            status="withdrawn",
            dry_run=False,
            channel=channel,
            version=version,
            sequence=next_sequence,
            writes=[{"key": snapshot_key, "result": write_result}],
            pointer_revision=new_revision,
            channel_metadata_sha256=hashlib.sha256(channel_bytes).hexdigest(),
        )

    _ = _policy(current, key_id, revoked)
    return {
        **_base_result(
            action="withdraw",
            status="planned",
            dry_run=True,
            channel=channel,
            version=version,
            sequence=next_sequence,
        ),
        "planned_operations": [
            "signed-channel-metadata",
            f"pointer:channels/{channel}/pointer.json",
        ],
    }
