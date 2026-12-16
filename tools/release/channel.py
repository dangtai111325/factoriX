"""Minimal TUF static channel trust layer built on python-tuf.

This is a minimal TUF static repository (root/targets/snapshot/timestamp roles
plus target artifacts), not a claim of full deployment PKI or a custom protocol.
All TUF metadata creation, canonicalization, signing, signature/threshold
verification, expiry and anti-rollback behavior is delegated to python-tuf and
securesystemslib.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any, Mapping, Sequence

from .channel_store import (
    READABLE_CHANNELS,
    WRITABLE_CHANNELS,
    StaticRepositoryStore,
    StoreError,
)
from .inventory import version_key
from . import windows_channel_init
from . import windows_key_acl

try:
    from cryptography.hazmat.primitives import serialization
    from securesystemslib.signer import CryptoSigner, Signer
    from tuf.api.exceptions import RepositoryError, UnsignedMetadataError
    from tuf.api.metadata import (
        Key,
        MetaFile,
        Metadata,
        Role,
        Root,
        Snapshot,
        TargetFile,
        Targets,
        Timestamp,
    )
    from tuf.ngclient import Updater
    from tuf.ngclient.config import UpdaterConfig
    from tuf.repository import Repository

    _TUF_IMPORT_ERROR: Exception | None = None
except ImportError as exc:  # pragma: no cover - exercised by missing-dependency test
    serialization = None  # type: ignore[assignment]
    CryptoSigner = None  # type: ignore[assignment]
    Signer = None  # type: ignore[assignment]
    RepositoryError = Exception  # type: ignore[assignment]
    UnsignedMetadataError = Exception  # type: ignore[assignment]
    Key = MetaFile = Metadata = Role = Root = Snapshot = TargetFile = Targets = Timestamp = object  # type: ignore[assignment]
    Updater = UpdaterConfig = Repository = object  # type: ignore[assignment]
    _TUF_IMPORT_ERROR = exc

_RepositoryBase = Repository if _TUF_IMPORT_ERROR is None else object


class ChannelError(RuntimeError):
    """Base signed-channel failure."""


class TufDependencyError(ChannelError):
    """The pinned python-tuf dependency is missing or unusable."""


class MetadataError(ChannelError):
    """Malformed, out-of-bounds or mismatched release/channel metadata."""


class RepositoryStateError(ChannelError):
    """TUF repository state is missing, inconsistent or unsafe."""


class PolicyError(ChannelError):
    """Channel/publication policy refusal."""


class PublicationError(ChannelError):
    """Publication or repository integrity failure."""


class QualificationError(PolicyError):
    """Required platform qualification is missing or not PASS."""


TUF_REQUIREMENTS_FILE = "tools/release/requirements-release.txt"
PRODUCT = "factorix"
ALL_CHANNELS = READABLE_CHANNELS
WRITABLE = WRITABLE_CHANNELS
DEFAULT_CHANNEL = "staging"
PLATFORMS = ("linux/amd64", "windows/amd64")
ACTIONS = ("publish", "promote", "withdraw")
ROLES = ("root", "targets", "snapshot", "timestamp")

MAX_METADATA_BYTES = 256 * 1024
MAX_KEY_FILE_BYTES = 16 * 1024
MAX_STRING = 512
MAX_ARTIFACT_BYTES = 32 * 1024**3
MAX_SEQUENCE = 2**31 - 1
MAX_CONFIG_SCHEMA = 1_000_000
MAX_REMOTE_MANIFEST_BYTES = 4 * 1024 * 1024
ALEMBIC_HEAD_RE = re.compile(r"[A-Za-z0-9_]{1,120}")
APP_CONTRACT_DEPENDENCIES = ("postgres", "rabbitmq", "tdengine")
MAX_APP_CONTRACT_RELEASE_NOTES_BYTES = 8000
REMOTE_REPOSITORY_STAGING = "ghcr.io/dangtai111325/factorix-appliance-staging"
REMOTE_REPOSITORY_INTERNAL = "ghcr.io/dangtai111325/factorix-appliance"
REMOTE_REPOSITORIES = (REMOTE_REPOSITORY_STAGING, REMOTE_REPOSITORY_INTERNAL)
REMOTE_REPOSITORY_BY_CHANNEL = {"staging": REMOTE_REPOSITORY_STAGING, "internal": REMOTE_REPOSITORY_INTERNAL}

ROOT_TTL = timedelta(days=365)
TARGETS_TTL = timedelta(days=30)
SNAPSHOT_TTL = timedelta(days=14)
TIMESTAMP_TTL = timedelta(days=1)
DEFAULT_TTLS = {
    "root": ROOT_TTL,
    "targets": TARGETS_TTL,
    "snapshot": SNAPSHOT_TTL,
    "timestamp": TIMESTAMP_TTL,
}

SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
ARTIFACT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip")
OCI_REF_RE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,191}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,127})")
OCI_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
UTC_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)")


def require_tuf() -> None:
    if _TUF_IMPORT_ERROR is not None:
        raise TufDependencyError(
            "python-tuf (tuf==7.0.1, securesystemslib==1.6.0) is required for signed "
            f"channel operations; install the pinned release dependencies from {TUF_REQUIREMENTS_FILE}"
        ) from _TUF_IMPORT_ERROR


def require_writable_channel(channel: str) -> str:
    if not isinstance(channel, str):
        raise PolicyError(f"Unsupported channel: {channel!r}")
    if channel == "stable":
        raise PolicyError("Stable channel publication is not allowed in this beta plan")
    if channel not in WRITABLE_CHANNELS:
        raise PolicyError(f"Unsupported channel for publication: {channel!r}")
    return channel


def validate_read_channel(channel: str) -> str:
    if not isinstance(channel, str) or channel not in READABLE_CHANNELS:
        raise PolicyError(f"Unsupported channel: {channel!r}")
    return channel


# --------------------------------------------------------------------------- JSON/schema
def _reject_constant(value: str) -> Any:
    raise MetadataError(f"Non-finite JSON number is not allowed: {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise MetadataError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def encode_json(value: Any) -> bytes:
    """Encode a release/channel target payload deterministically (not a signature format)."""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise MetadataError("Value cannot be encoded as JSON") from exc


def parse_json_strict(raw: bytes, *, max_bytes: int = MAX_METADATA_BYTES) -> Any:
    """Parse strict UTF-8 JSON rejecting duplicate keys, non-finite numbers and oversized input."""
    if not isinstance(raw, (bytes, bytearray)):
        raise MetadataError("JSON input must be bytes")
    data = bytes(raw)
    if not data or len(data) > max_bytes:
        raise MetadataError("JSON document is empty or exceeds its size bound")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MetadataError("JSON document is not valid UTF-8") from exc
    try:
        return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except MetadataError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise MetadataError("Malformed JSON document") from exc


def format_utc(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise MetadataError("Timestamps must be timezone-aware UTC datetimes")
    value = value.astimezone(timezone.utc)
    if value.microsecond:
        return value.replace(tzinfo=None).isoformat(timespec="microseconds") + "Z"
    return value.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def parse_utc_timestamp(value: Any, label: str = "timestamp") -> datetime:
    if not isinstance(value, str) or len(value) > 64 or not UTC_TIMESTAMP_RE.fullmatch(value):
        raise MetadataError(f"{label} must be a bounded RFC3339 UTC timestamp")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise MetadataError(f"Invalid {label}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise MetadataError(f"{label} must be UTC")
    parsed = parsed.astimezone(timezone.utc)
    if not (2020 <= parsed.year <= 2100):
        raise MetadataError(f"{label} is outside the allowed year bounds")
    return parsed


def resolve_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise MetadataError("now must be a timezone-aware datetime")
    return now.astimezone(timezone.utc)


def _expect_dict(value: Any, required: set[str] | tuple[str, ...], optional: set[str] | tuple[str, ...] = (), label: str = "object") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MetadataError(f"{label} must be an object")
    required_set = set(required)
    allowed = required_set | set(optional)
    keys = set(value.keys())
    missing = required_set - keys
    extra = keys - allowed
    if missing or extra:
        raise MetadataError(f"{label} has unexpected fields (missing={sorted(missing)}, extra={sorted(extra)})")
    return value


def _expect_str(value: Any, name: str, *, max_len: int = MAX_STRING, pattern: re.Pattern[str] | None = None) -> str:
    if not isinstance(value, str) or not (1 <= len(value) <= max_len):
        raise MetadataError(f"Invalid {name}")
    if pattern is not None and not pattern.fullmatch(value):
        raise MetadataError(f"Invalid {name}")
    return value


def _expect_int(value: Any, name: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (minimum <= value <= maximum):
        raise MetadataError(f"Invalid {name}")
    return value


def _expect_version(value: Any, name: str = "version") -> str:
    if not isinstance(value, str):
        raise MetadataError(f"Invalid {name}")
    try:
        return version_key(value)
    except ValueError as exc:
        raise MetadataError(f"Invalid {name}") from exc


def validate_artifact(value: Any) -> dict[str, Any]:
    artifact = _expect_dict(value, {"name", "length", "sha256"}, label="artifact")
    _expect_str(artifact["name"], "artifact.name", max_len=128, pattern=ARTIFACT_NAME_RE)
    _expect_int(artifact["length"], "artifact.length", minimum=1, maximum=MAX_ARTIFACT_BYTES)
    _expect_str(artifact["sha256"], "artifact.sha256", max_len=64, pattern=SHA256_RE)
    return artifact


def validate_oci(value: Any) -> dict[str, str]:
    # Format validation only: reference is the local image alias, manifest_digest
    # is the exported OCI manifest descriptor digest and config_identity is the
    # local image config identity. This does not claim registry verification.
    oci = _expect_dict(value, {"reference", "manifest_digest", "config_identity"}, label="oci")
    _expect_str(oci["reference"], "oci.reference", max_len=256, pattern=OCI_REF_RE)
    _expect_str(oci["manifest_digest"], "oci.manifest_digest", max_len=71, pattern=OCI_DIGEST_RE)
    _expect_str(oci["config_identity"], "oci.config_identity", max_len=71, pattern=OCI_DIGEST_RE)
    return oci


def validate_remote_oci(value: Any) -> dict[str, Any]:
    remote = _expect_dict(
        value,
        {"repository", "platform", "manifest_digest", "config_identity", "manifest_length"},
        label="remote_oci",
    )
    repository = _expect_str(remote["repository"], "remote_oci.repository", max_len=256)
    if repository not in REMOTE_REPOSITORIES:
        raise MetadataError("Unsupported remote OCI repository")
    _expect_str(remote["platform"], "remote_oci.platform", max_len=32)
    if remote["platform"] != "linux/amd64":
        raise MetadataError("Unsupported remote OCI platform")
    _expect_str(remote["manifest_digest"], "remote_oci.manifest_digest", max_len=71, pattern=OCI_DIGEST_RE)
    _expect_str(remote["config_identity"], "remote_oci.config_identity", max_len=71, pattern=OCI_DIGEST_RE)
    _expect_int(remote["manifest_length"], "remote_oci.manifest_length", minimum=1, maximum=MAX_REMOTE_MANIFEST_BYTES)
    return remote


def _valid_image_alias(value: Any) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= 255) or "@" in value:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    repository, separator, tag = value.rpartition(":")
    if not separator or not (1 <= len(repository) <= 200) or repository.startswith("/") or repository.endswith("/") or "//" in repository:
        return False
    if not re.fullmatch(r"[a-z0-9._/-]+", repository):
        return False
    return bool(1 <= len(tag) <= 128 and not tag.startswith("-") and re.fullmatch(r"[A-Za-z0-9._-]+", tag))


def validate_app_contract(value: Any, *, expected_alembic_head: str | None = None) -> dict[str, Any]:
    document = _expect_dict(value, {"alembic_head", "dependencies", "release_notes"}, label="app_contract")
    alembic_head = document["alembic_head"]
    if not isinstance(alembic_head, str) or not ALEMBIC_HEAD_RE.fullmatch(alembic_head):
        raise MetadataError("Invalid app_contract alembic_head")
    if expected_alembic_head is not None and alembic_head != expected_alembic_head:
        raise MetadataError("app_contract alembic_head mismatch")
    dependencies = _expect_dict(
        document["dependencies"],
        set(APP_CONTRACT_DEPENDENCIES),
        label="app_contract.dependencies",
    )
    for name in APP_CONTRACT_DEPENDENCIES:
        entry = _expect_dict(
            dependencies[name],
            {"alias", "image_id", "manifest_digest"},
            label=f"app_contract.dependencies.{name}",
        )
        if not _valid_image_alias(entry["alias"]):
            raise MetadataError(f"Invalid app_contract dependency alias for {name}")
        _expect_str(
            entry["image_id"],
            f"app_contract.dependencies.{name}.image_id",
            max_len=71,
            pattern=OCI_DIGEST_RE,
        )
        _expect_str(
            entry["manifest_digest"],
            f"app_contract.dependencies.{name}.manifest_digest",
            max_len=71,
            pattern=OCI_DIGEST_RE,
        )
    notes = document["release_notes"]
    if not isinstance(notes, str):
        raise MetadataError("Invalid app_contract release_notes")
    try:
        encoded = notes.encode("utf-8")
    except UnicodeEncodeError:
        raise MetadataError("Invalid app_contract release_notes") from None
    if len(encoded) > MAX_APP_CONTRACT_RELEASE_NOTES_BYTES:
        raise MetadataError("app_contract release_notes exceeds its size bound")
    return document


def validate_compatibility(value: Any) -> dict[str, Any]:
    compatibility = _expect_dict(value, {"minimum_agent", "minimum_config_schema"}, label="compatibility")
    _expect_version(compatibility["minimum_agent"], "compatibility.minimum_agent")
    _expect_int(compatibility["minimum_config_schema"], "compatibility.minimum_config_schema", minimum=1, maximum=MAX_CONFIG_SCHEMA)
    return compatibility


def make_release_metadata(
    *,
    version: str,
    source_commit: str,
    platform: str,
    artifact_name: str,
    artifact_length: int,
    artifact_sha256: str,
    oci_reference: str,
    oci_manifest_digest: str,
    oci_config_identity: str,
    minimum_agent: str,
    minimum_config_schema: int,
    remote_oci: Mapping[str, Any] | None = None,
    app_contract: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if app_contract is not None and remote_oci is None:
        raise MetadataError("app_contract requires schema 2 remote OCI metadata")
    document: dict[str, Any] = {
        "schema_version": 1 if remote_oci is None else 2,
        "product": PRODUCT,
        "version": version,
        "source_commit": source_commit,
        "platform": platform,
        "artifact": {"name": artifact_name, "length": artifact_length, "sha256": artifact_sha256},
        "oci": {
            "reference": oci_reference,
            "manifest_digest": oci_manifest_digest,
            "config_identity": oci_config_identity,
        },
        "compatibility": {
            "minimum_agent": minimum_agent,
            "minimum_config_schema": minimum_config_schema,
        },
    }
    if remote_oci is not None:
        if not isinstance(remote_oci, Mapping):
            raise MetadataError("remote_oci must be an object")
        document["remote_oci"] = copy.deepcopy(dict(remote_oci))
    if app_contract is not None:
        if not isinstance(app_contract, Mapping):
            raise MetadataError("app_contract must be an object")
        document["app_contract"] = copy.deepcopy(dict(app_contract))
    validate_release_metadata(document)
    return document


def validate_release_metadata(
    value: Any,
    *,
    expected_version: str | None = None,
    expected_platform: str | None = None,
    expected_source_commit: str | None = None,
    expected_artifact_sha256: str | None = None,
    expected_oci_digest: str | None = None,
    expected_channel: str | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MetadataError("release metadata must be an object")
    schema_version = _expect_int(value.get("schema_version"), "schema_version", minimum=1, maximum=2)
    required = {"schema_version", "product", "version", "source_commit", "platform", "artifact", "oci", "compatibility"}
    optional: set[str] = set()
    if schema_version == 2:
        required.add("remote_oci")
        optional.add("app_contract")
    document = _expect_dict(value, required, optional=optional, label="release metadata")
    if document["product"] != PRODUCT:
        raise MetadataError("Unsupported product")
    version = _expect_version(document["version"], "version")
    _expect_str(document["source_commit"], "source_commit", max_len=40, pattern=COMMIT_RE)
    platform = _expect_str(document["platform"], "platform", max_len=32)
    if platform not in PLATFORMS:
        raise MetadataError("Unsupported platform")
    artifact = validate_artifact(document["artifact"])
    oci = validate_oci(document["oci"])
    validate_compatibility(document["compatibility"])
    remote_oci = validate_remote_oci(document["remote_oci"]) if schema_version == 2 else None
    if "app_contract" in document:
        if schema_version != 2:
            raise MetadataError("app_contract requires schema 2 release metadata")
        validate_app_contract(document["app_contract"])
    if remote_oci is not None:
        if platform != "linux/amd64" or remote_oci["platform"] != platform:
            raise MetadataError("Remote OCI platform mismatch")
        if not artifact["name"].endswith("-online.zip"):
            raise MetadataError("Remote OCI release requires an online-dependency artifact")
        if remote_oci["config_identity"] != oci["config_identity"]:
            raise MetadataError("Remote OCI config identity mismatch")
        if expected_channel is not None:
            repository = REMOTE_REPOSITORY_BY_CHANNEL.get(expected_channel)
            if repository is None or remote_oci["repository"] != repository:
                raise MetadataError("Remote OCI repository does not match channel")
    if expected_version is not None and version != expected_version:
        raise MetadataError("Version mismatch")
    if expected_platform is not None and platform != expected_platform:
        raise MetadataError("Platform mismatch")
    if expected_source_commit is not None and document["source_commit"] != expected_source_commit:
        raise MetadataError("Source commit mismatch")
    if expected_artifact_sha256 is not None and document["artifact"]["sha256"] != expected_artifact_sha256:
        raise MetadataError("Artifact digest mismatch")
    if expected_oci_digest is not None and document["oci"]["manifest_digest"] != expected_oci_digest:
        raise MetadataError("OCI digest mismatch")
    return document


def make_pointer(
    *,
    action: str,
    channel: str,
    sequence: int,
    version: str | None = None,
    platform: str | None = None,
    source_commit: str | None = None,
    artifact: Mapping[str, Any] | None = None,
    oci: Mapping[str, Any] | None = None,
    compatibility: Mapping[str, Any] | None = None,
    release_target: str | None = None,
    release_metadata_sha256: str | None = None,
    withdrawn_version: str | None = None,
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": 1,
        "product": PRODUCT,
        "channel": channel,
        "action": action,
        "sequence": sequence,
        "version": version,
        "platform": platform,
        "source_commit": source_commit,
        "artifact": dict(artifact) if artifact is not None else None,
        "oci": dict(oci) if oci is not None else None,
        "compatibility": dict(compatibility) if compatibility is not None else None,
        "release_target": release_target,
        "release_metadata_sha256": release_metadata_sha256,
        "withdrawn_version": withdrawn_version,
    }
    validate_pointer(document)
    return document


def validate_pointer(
    value: Any,
    *,
    expected_channel: str | None = None,
    expected_version: str | None = None,
    expected_platform: str | None = None,
) -> dict[str, Any]:
    document = _expect_dict(
        value,
        {
            "schema_version",
            "product",
            "channel",
            "action",
            "sequence",
            "version",
            "platform",
            "source_commit",
            "artifact",
            "oci",
            "compatibility",
            "release_target",
            "release_metadata_sha256",
            "withdrawn_version",
        },
        label="channel pointer",
    )
    _expect_int(document["schema_version"], "schema_version", minimum=1, maximum=1)
    if document["product"] != PRODUCT:
        raise MetadataError("Unsupported product")
    channel = _expect_str(document["channel"], "channel", max_len=32)
    if channel not in READABLE_CHANNELS:
        raise MetadataError("Unsupported channel")
    action = document["action"]
    if action not in ACTIONS:
        raise MetadataError("Unsupported channel action")
    _expect_int(document["sequence"], "sequence", minimum=1, maximum=MAX_SEQUENCE)
    if expected_channel is not None and channel != expected_channel:
        raise MetadataError("Channel mismatch")
    if action == "withdraw":
        _expect_version(document["withdrawn_version"], "withdrawn_version")
        for field in (
            "version",
            "platform",
            "source_commit",
            "artifact",
            "oci",
            "compatibility",
            "release_target",
            "release_metadata_sha256",
        ):
            if document[field] is not None:
                raise MetadataError(f"Withdraw pointer must not include {field}")
        if expected_version is not None and document["withdrawn_version"] != expected_version:
            raise MetadataError("Version mismatch")
        return document
    if document["withdrawn_version"] is not None:
        raise MetadataError("Active channel pointer must not include withdrawn_version")
    version = _expect_version(document["version"], "version")
    _expect_str(document["source_commit"], "source_commit", max_len=40, pattern=COMMIT_RE)
    platform = _expect_str(document["platform"], "platform", max_len=32)
    if platform not in PLATFORMS:
        raise MetadataError("Unsupported platform")
    validate_artifact(document["artifact"])
    validate_oci(document["oci"])
    validate_compatibility(document["compatibility"])
    _expect_str(document["release_target"], "release_target", max_len=256)
    _expect_str(document["release_metadata_sha256"], "release_metadata_sha256", max_len=64, pattern=SHA256_RE)
    if expected_version is not None and version != expected_version:
        raise MetadataError("Version mismatch")
    if expected_platform is not None and platform != expected_platform:
        raise MetadataError("Platform mismatch")
    return document


# --------------------------------------------------------------------------- target paths
def pointer_target_path(channel: str) -> str:
    validate_read_channel(channel)
    return f"channels/{channel}/current.json"


def release_target_path(version: str, platform: str) -> str:
    version_key(version)
    if platform not in PLATFORMS:
        raise MetadataError("Unsupported platform")
    return f"releases/{version}/{platform.replace('/', '-')}/release.json"


def package_provenance_target_path(version: str, platform: str) -> str:
    version_key(version)
    if platform not in PLATFORMS:
        raise MetadataError("Unsupported platform")
    return f"releases/{version}/{platform.replace('/', '-')}/package-provenance.json"


def validate_package_provenance(
    value: Any,
    *,
    expected_artifact_sha256: str,
    expected_release_metadata_sha256: str,
) -> dict[str, Any]:
    document = _expect_dict(
        value,
        {
            "schema_version",
            "artifact_sha256",
            "release_metadata_sha256",
            "manifest_sha256",
            "package_fingerprint",
            "compose_sha256",
        },
        label="package provenance",
    )
    _expect_int(document["schema_version"], "schema_version", minimum=1, maximum=1)
    for field in (
        "artifact_sha256",
        "release_metadata_sha256",
        "manifest_sha256",
        "package_fingerprint",
        "compose_sha256",
    ):
        _expect_str(document[field], field, max_len=64, pattern=SHA256_RE)
    if not isinstance(expected_artifact_sha256, str) or not SHA256_RE.fullmatch(expected_artifact_sha256):
        raise MetadataError("Invalid expected artifact digest")
    if not isinstance(expected_release_metadata_sha256, str) or not SHA256_RE.fullmatch(expected_release_metadata_sha256):
        raise MetadataError("Invalid expected release metadata digest")
    if document["artifact_sha256"] != expected_artifact_sha256:
        raise MetadataError("Artifact digest mismatch")
    if document["release_metadata_sha256"] != expected_release_metadata_sha256:
        raise MetadataError("Release metadata digest mismatch")
    return document


def artifact_target_path(version: str, platform: str, artifact_name: str) -> str:
    version_key(version)
    if platform not in PLATFORMS:
        raise MetadataError("Unsupported platform")
    if not ARTIFACT_NAME_RE.fullmatch(artifact_name):
        raise MetadataError("Invalid artifact name")
    return f"artifacts/{version}/{platform.replace('/', '-')}/{artifact_name}"


# --------------------------------------------------------------------------- keys/signers
def load_signer(path: Path) -> Any:
    require_tuf()
    p = Path(path)
    if os.name == "nt":
        try:
            data = windows_key_acl.read_owner_only_key(p, MAX_KEY_FILE_BYTES)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise PolicyError(str(exc)) from exc
    else:
        if p.is_symlink():
            raise PolicyError("Signing key path must not be a symlink")
        try:
            info = p.lstat()
        except OSError as exc:
            raise PolicyError("Unable to inspect signing key file") from exc
        if not stat.S_ISREG(info.st_mode):
            raise PolicyError("Signing key path is not a regular file")
        if info.st_mode & 0o077:
            raise PolicyError("Signing key file must be owner-only (0600)")
        if info.st_size <= 0 or info.st_size > MAX_KEY_FILE_BYTES:
            raise PolicyError("Signing key file is empty or exceeds its size bound")
        try:
            data = p.read_bytes()
        except OSError as exc:
            raise PolicyError("Unable to read signing key file") from exc
    try:
        private_key = serialization.load_pem_private_key(data, password=None)
    except Exception as exc:
        raise PolicyError("Unable to load PEM/PKCS8 signing key") from exc
    try:
        return CryptoSigner(private_key)
    except Exception as exc:
        raise PolicyError("Unsupported signing key material") from exc


def load_role_signers(paths_by_role: Mapping[str, Sequence[Path]]) -> dict[str, list[Any]]:
    require_tuf()
    result: dict[str, list[Any]] = {}
    for role in ROLES:
        paths = list(paths_by_role.get(role, ()) or ())
        if not paths:
            continue
        signers = [load_signer(Path(path)) for path in paths]
        keyids = [signer.public_key.keyid for signer in signers]
        if len(set(keyids)) != len(keyids):
            raise PolicyError(f"Duplicate signing keys supplied for role {role}")
        result[role] = signers
    return result


def _sign_metadata(md: Any, signers: Sequence[Any]) -> None:
    md.signatures.clear()
    for signer in signers:
        md.sign(signer, append=True)


def _require_role_signers(signers: Mapping[str, Sequence[Any]] | None, roles: Sequence[str]) -> dict[str, list[Any]]:
    if signers is None:
        raise PolicyError("Signing keys are required to apply channel changes")
    result: dict[str, list[Any]] = {}
    for role in roles:
        items = list(signers.get(role, ()) or ())
        if not items:
            raise PolicyError(f"At least one {role} signing key is required to apply channel changes")
        keyids = [signer.public_key.keyid for signer in items]
        if len(set(keyids)) != len(keyids):
            raise PolicyError(f"Duplicate signing keys supplied for role {role}")
        result[role] = items
    return result


def _verify_delegate_checked(verifier: Any, role: str, payload: bytes, signatures: Any, message: str) -> None:
    try:
        verifier.verify_delegate(role, payload, signatures)
    except Exception as exc:
        raise PublicationError(f"{message}: {exc}") from exc


def _validate_ttls(ttls: Mapping[str, timedelta] | None) -> dict[str, timedelta]:
    result = dict(DEFAULT_TTLS)
    if ttls:
        for role, value in ttls.items():
            if role not in ROLES or not isinstance(value, timedelta) or value <= timedelta(0):
                raise PolicyError(f"Invalid metadata TTL for role {role!r}")
            result[role] = value
    return result


# --------------------------------------------------------------------------- publisher repository
class StaticTUFRepository(_RepositoryBase):
    """Thin ``tuf.repository.Repository`` implementation over our static store.

    Version increments, snapshot/timestamp coordination and rollback checks of
    the metadata versions are provided by python-tuf's Repository base class;
    signing and threshold verification are provided by python-tuf Metadata/Root.
    """

    def __init__(
        self,
        store: StaticRepositoryStore,
        channel: str,
        signers: Mapping[str, Sequence[Any]],
        *,
        now: datetime,
        ttls: Mapping[str, timedelta] | None = None,
        expected_latest_sha: Mapping[str, str | None] | None = None,
    ):
        require_tuf()
        self.store = store
        self.channel = require_writable_channel(channel)
        self._signers = _require_role_signers(signers, ("targets", "snapshot", "timestamp"))
        self._now = resolve_now(now)
        self._ttls = _validate_ttls(ttls)
        self._expected_latest_sha = dict(expected_latest_sha or {})
        root_bytes = store.read_metadata(self.channel, "root")
        if root_bytes is None:
            raise RepositoryStateError(f"TUF repository is not initialized for channel {self.channel!r}")
        self._root_md = Metadata.from_bytes(root_bytes)
        if not isinstance(self._root_md.signed, Root):
            raise RepositoryStateError("Repository root metadata has the wrong type")
        self._root_md.signed.verify_delegate(Root.type, self._root_md.signed_bytes, self._root_md.signatures)
        for role in ("targets", "snapshot", "timestamp"):
            role_obj = self._root_md.signed.roles.get(role)
            if role_obj is None:
                raise RepositoryStateError(f"Repository root metadata is missing role {role}")
            available = {signer.public_key.keyid for signer in self._signers[role]} & set(role_obj.keyids)
            if len(available) < role_obj.threshold:
                raise PolicyError(
                    f"Insufficient authorized {role} signing keys supplied: {len(available)}/{role_obj.threshold}"
                )
        timestamp_bytes = store.read_metadata(self.channel, "timestamp")
        if timestamp_bytes is None:
            raise RepositoryStateError("Repository timestamp metadata is missing")
        timestamp_md = Metadata.from_bytes(timestamp_bytes)
        self._root_md.signed.verify_delegate(Timestamp.type, timestamp_md.signed_bytes, timestamp_md.signatures)
        self._versions = {Timestamp.type: timestamp_md.signed.version, Root.type: self._root_md.signed.version}
        snapshot_version = timestamp_md.signed.snapshot_meta.version
        snapshot_bytes = store.read_versioned_metadata(self.channel, "snapshot", snapshot_version)
        if snapshot_bytes is None:
            raise RepositoryStateError("Repository snapshot metadata is missing")
        snapshot_md = Metadata.from_bytes(snapshot_bytes)
        self._root_md.signed.verify_delegate(Snapshot.type, snapshot_md.signed_bytes, snapshot_md.signatures)
        timestamp_md.signed.snapshot_meta.verify_length_and_hashes(snapshot_bytes)
        self._versions[Snapshot.type] = snapshot_md.signed.version
        targets_meta = snapshot_md.signed.meta.get("targets.json")
        if targets_meta is None:
            raise RepositoryStateError("Repository snapshot does not list targets.json")
        targets_bytes = store.read_versioned_metadata(self.channel, "targets", targets_meta.version)
        if targets_bytes is None:
            raise RepositoryStateError("Repository targets metadata is missing")
        targets_md = Metadata.from_bytes(targets_bytes)
        self._root_md.signed.verify_delegate(Targets.type, targets_md.signed_bytes, targets_md.signatures)
        targets_meta.verify_length_and_hashes(targets_bytes)
        self._versions[Targets.type] = targets_md.signed.version
        self._targets_info = MetaFile.from_data(targets_md.signed.version, targets_bytes, ["sha256"])
        self._snapshot_info = MetaFile.from_data(snapshot_md.signed.version, snapshot_bytes, ["sha256"])

    @property
    def metadata_versions(self) -> dict[str, int]:
        return dict(self._versions)

    @property
    def targets_infos(self) -> dict[str, Any]:
        return {"targets.json": self._targets_info}

    @property
    def snapshot_info(self) -> Any:
        return self._snapshot_info

    def open(self, role: str) -> Any:
        require_tuf()
        if role == Root.type:
            data = self.store.read_metadata(self.channel, "root")
            if data is None:
                raise RepositoryStateError("Repository root metadata is missing")
            md = Metadata.from_bytes(data)
            if not isinstance(md.signed, Root):
                raise RepositoryStateError("Repository root metadata has the wrong type")
            md.signed.verify_delegate(Root.type, md.signed_bytes, md.signatures)
            return md
        if role == Timestamp.type:
            data = self.store.read_metadata(self.channel, "timestamp")
            if data is None:
                raise RepositoryStateError("Repository timestamp metadata is missing")
            md = Metadata.from_bytes(data)
            if not isinstance(md.signed, Timestamp):
                raise RepositoryStateError("Repository timestamp metadata has the wrong type")
            self._root_md.signed.verify_delegate(Timestamp.type, md.signed_bytes, md.signatures)
            return md
        if role == Snapshot.type:
            timestamp_md = self.open(Timestamp.type)
            version = timestamp_md.signed.snapshot_meta.version
            data = self.store.read_versioned_metadata(self.channel, "snapshot", version)
            if data is None:
                raise RepositoryStateError("Repository snapshot metadata is missing")
            md = Metadata.from_bytes(data)
            if not isinstance(md.signed, Snapshot):
                raise RepositoryStateError("Repository snapshot metadata has the wrong type")
            self._root_md.signed.verify_delegate(Snapshot.type, md.signed_bytes, md.signatures)
            timestamp_md.signed.snapshot_meta.verify_length_and_hashes(data)
            return md
        if role == Targets.type:
            snapshot_md = self.open(Snapshot.type)
            meta = snapshot_md.signed.meta.get("targets.json")
            if meta is None:
                raise RepositoryStateError("Repository snapshot does not list targets.json")
            data = self.store.read_versioned_metadata(self.channel, "targets", meta.version)
            if data is None:
                raise RepositoryStateError("Repository targets metadata is missing")
            md = Metadata.from_bytes(data)
            if not isinstance(md.signed, Targets):
                raise RepositoryStateError("Repository targets metadata has the wrong type")
            self._root_md.signed.verify_delegate(Targets.type, md.signed_bytes, md.signatures)
            meta.verify_length_and_hashes(data)
            return md
        raise RepositoryStateError(f"Unsupported TUF metadata role: {role!r}")

    def close(self, role: str, md: Any) -> None:
        require_tuf()
        if role not in ROLES:
            raise RepositoryStateError(f"Unsupported TUF metadata role: {role!r}")
        if role == Root.type:
            signers = list(self._signers.get(role, []) or [])
        else:
            signers = list(self._signers.get(role, []) or [])
        if not signers:
            raise PolicyError(f"At least one {role} signing key is required to publish metadata")
        md.signed.version += 1
        md.signed.expires = self._now + self._ttls[role]
        _sign_metadata(md, signers)
        if role == Root.type:
            md.signed.verify_delegate(Root.type, md.signed_bytes, md.signatures)
        else:
            self._root_md.signed.verify_delegate(role, md.signed_bytes, md.signatures)
        data = md.to_bytes()
        expected = self._expected_latest_sha.get(role)
        self.store.write_metadata(self.channel, role, md.signed.version, data, expected_previous_sha256=expected)
        self._versions[role] = md.signed.version
        if role == Targets.type:
            self._targets_info = MetaFile.from_data(md.signed.version, data, ["sha256"])
        elif role == Snapshot.type:
            self._snapshot_info = MetaFile.from_data(md.signed.version, data, ["sha256"])


# --------------------------------------------------------------------------- repository init/rotation
def initialize_repository(
    repository: Path | StaticRepositoryStore,
    channel: str,
    *,
    role_signers: Mapping[str, Sequence[Any]],
    thresholds: Mapping[str, int] | None = None,
    apply: bool = False,
    now: datetime | None = None,
    ttls: Mapping[str, timedelta] | None = None,
) -> dict[str, Any]:
    require_tuf()
    channel = require_writable_channel(channel)
    now_dt = resolve_now(now)
    ttl_values = _validate_ttls(ttls)
    thresholds = dict(thresholds or {})
    signers: dict[str, list[Any]] = {}
    for role in ROLES:
        items = list(role_signers.get(role, ()) or ())
        if not items:
            raise PolicyError(f"At least one {role} signing key is required to initialize a repository")
        keyids = [signer.public_key.keyid for signer in items]
        if len(set(keyids)) != len(keyids):
            raise PolicyError(f"Duplicate signing keys supplied for role {role}")
        threshold = thresholds.get(role, 1)
        if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 1 or threshold > len(items):
            raise PolicyError(f"Invalid {role} threshold {threshold!r} for {len(items)} supplied keys")
        signers[role] = items

    keys = {signer.public_key.keyid: signer.public_key for items in signers.values() for signer in items}
    roles = {
        role: Role(keyids=[signer.public_key.keyid for signer in signers[role]], threshold=thresholds.get(role, 1))
        for role in ROLES
    }
    root_signed = Root(
        version=1,
        expires=now_dt + ttl_values["root"],
        keys=keys,
        roles=roles,
        consistent_snapshot=True,
    )
    root_md = Metadata(root_signed)
    _sign_metadata(root_md, signers["root"])
    _verify_delegate_checked(root_signed, Root.type, root_md.signed_bytes, root_md.signatures, "Root metadata cannot meet its root threshold")

    targets_md = Metadata(Targets(version=1, expires=now_dt + ttl_values["targets"], targets={}))
    _sign_metadata(targets_md, signers["targets"])
    _verify_delegate_checked(root_signed, Targets.type, targets_md.signed_bytes, targets_md.signatures, "Targets metadata cannot meet its threshold")
    targets_bytes = targets_md.to_bytes()

    snapshot_signed = Snapshot(
        version=1,
        expires=now_dt + ttl_values["snapshot"],
        meta={"targets.json": MetaFile.from_data(1, targets_bytes, ["sha256"])},
    )
    snapshot_md = Metadata(snapshot_signed)
    _sign_metadata(snapshot_md, signers["snapshot"])
    _verify_delegate_checked(root_signed, Snapshot.type, snapshot_md.signed_bytes, snapshot_md.signatures, "Snapshot metadata cannot meet its threshold")
    snapshot_bytes = snapshot_md.to_bytes()

    timestamp_signed = Timestamp(
        version=1,
        expires=now_dt + ttl_values["timestamp"],
        snapshot_meta=MetaFile.from_data(1, snapshot_bytes, ["sha256"]),
    )
    timestamp_md = Metadata(timestamp_signed)
    _sign_metadata(timestamp_md, signers["timestamp"])
    _verify_delegate_checked(root_signed, Timestamp.type, timestamp_md.signed_bytes, timestamp_md.signatures, "Timestamp metadata cannot meet its threshold")

    files = {
        "1.root.json": root_md.to_bytes(),
        "root.json": root_md.to_bytes(),
        "1.targets.json": targets_bytes,
        "1.snapshot.json": snapshot_bytes,
        "timestamp.json": timestamp_md.to_bytes(),
    }
    result: dict[str, Any] = {
        "action": "init",
        "status": "initialized" if apply else "planned",
        "dry_run": not apply,
        "channel": channel,
        "repository": str(repository.root if isinstance(repository, StaticRepositoryStore) else Path(repository)),
        "metadata_versions": {role: 1 for role in ROLES},
        "root_keyids": [signer.public_key.keyid for signer in signers["root"]],
        "role_keyids": {role: [signer.public_key.keyid for signer in signers[role]] for role in ROLES},
        "thresholds": {role: thresholds.get(role, 1) for role in ROLES},
        "metadata_files": sorted(files),
    }
    if apply:
        if os.name == "nt" and sys.platform == "win32":
            if isinstance(repository, StaticRepositoryStore):
                from .windows_channel_store import WindowsStaticRepositoryStore

                if type(repository) not in (StaticRepositoryStore, WindowsStaticRepositoryStore):
                    raise PolicyError(
                        "Custom StaticRepositoryStore subclasses are not supported for native Windows initialization"
                    )
                repository_path = repository.root
            else:
                repository_path = Path(repository)
            written = windows_channel_init.initialize_channel_directory(repository_path, channel, files)
        else:
            store = repository if isinstance(repository, StaticRepositoryStore) else StaticRepositoryStore(Path(repository))
            with store.lock_channel(channel):
                written = store.initialize_channel_metadata(channel, files)
        result["written"] = written
    return result


def rotate_root(
    repository: Path | StaticRepositoryStore,
    channel: str,
    *,
    old_root_signers: Sequence[Any],
    new_root_signers: Sequence[Any],
    new_threshold: int = 1,
    apply: bool = False,
    now: datetime | None = None,
    ttls: Mapping[str, timedelta] | None = None,
) -> dict[str, Any]:
    """Create the next root metadata version signed by old and new root thresholds."""
    require_tuf()
    channel = require_writable_channel(channel)
    now_dt = resolve_now(now)
    ttl_values = _validate_ttls(ttls)
    if not old_root_signers or not new_root_signers:
        raise PolicyError("Old and new root signing keys are required for root rotation")
    new_keyids = [signer.public_key.keyid for signer in new_root_signers]
    if len(set(new_keyids)) != len(new_keyids):
        raise PolicyError("Duplicate new root signing keys")
    if isinstance(new_threshold, bool) or not isinstance(new_threshold, int) or new_threshold < 1 or new_threshold > len(new_keyids):
        raise PolicyError("Invalid new root threshold")

    store = repository if isinstance(repository, StaticRepositoryStore) else StaticRepositoryStore(Path(repository))
    old_bytes = store.read_metadata(channel, "root")
    if old_bytes is None:
        raise RepositoryStateError(f"TUF repository is not initialized for channel {channel!r}")
    old_md = Metadata.from_bytes(old_bytes)
    if not isinstance(old_md.signed, Root):
        raise RepositoryStateError("Repository root metadata has the wrong type")
    _verify_delegate_checked(old_md.signed, Root.type, old_md.signed_bytes, old_md.signatures, "Existing root metadata is invalid")

    keys = dict(old_md.signed.keys)
    for signer in new_root_signers:
        keys[signer.public_key.keyid] = signer.public_key
    roles = {role: Role(list(role_obj.keyids), role_obj.threshold) for role, role_obj in old_md.signed.roles.items()}
    roles[Root.type] = Role(keyids=new_keyids, threshold=new_threshold)
    new_signed = Root(
        version=old_md.signed.version + 1,
        expires=now_dt + ttl_values["root"],
        keys=keys,
        roles=roles,
        consistent_snapshot=old_md.signed.consistent_snapshot,
    )
    new_md = Metadata(new_signed)
    seen: set[str] = set()
    for signer in list(old_root_signers) + list(new_root_signers):
        keyid = signer.public_key.keyid
        if keyid in seen:
            continue
        seen.add(keyid)
        new_md.sign(signer, append=True)
    # Verify both old-root and new-root thresholds through python-tuf.
    _verify_delegate_checked(old_md.signed, Root.type, new_md.signed_bytes, new_md.signatures, "New root metadata does not meet the old root threshold")
    _verify_delegate_checked(new_signed, Root.type, new_md.signed_bytes, new_md.signatures, "New root metadata does not meet the new root threshold")
    data = new_md.to_bytes()
    result = {
        "action": "rotate-root",
        "status": "rotated" if apply else "planned",
        "dry_run": not apply,
        "channel": channel,
        "root_version": new_signed.version,
        "root_keyids": new_keyids,
        "root_threshold": new_threshold,
        "root_sha256": hashlib.sha256(data).hexdigest(),
    }
    if apply:
        old_sha = store.read_metadata_sha256(channel, "root")
        with store.lock_channel(channel):
            store.write_metadata(channel, "root", new_signed.version, data, expected_previous_sha256=old_sha)
    return result
