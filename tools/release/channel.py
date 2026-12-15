"""Strict schema-versioned signed release/channel metadata.

The trust model is deliberately small and explicit: Ed25519 detached signatures
over canonical JSON payload bytes, pinned out-of-band public keys, monotonic
channel sequences, expiry, and minimal key-rotation/revocation metadata.  It is
not a TUF implementation and does not claim to provide TUF's roles, thresholds
or update framework properties.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping

from .inventory import version_key

try:  # pragma: no cover - exercised in the container with pinned cryptography
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

    _CRYPTO_IMPORT_ERROR: Exception | None = None
except ImportError as exc:  # pragma: no cover - optional backend for stdlib-only host paths
    InvalidSignature = Exception  # type: ignore[misc, assignment]
    serialization = None  # type: ignore[assignment]
    Ed25519PrivateKey = None  # type: ignore[assignment]
    Ed25519PublicKey = None  # type: ignore[assignment]
    _CRYPTO_IMPORT_ERROR = exc


class CryptoBackendError(RuntimeError):
    """Raised when the optional Ed25519 crypto backend is unavailable."""


class MetadataError(ValueError):
    """Malformed, out-of-bounds, expired or mismatched metadata."""


class SignatureError(MetadataError):
    """Signature or pinned-key verification failure."""


class SequenceError(MetadataError):
    """Rollback or non-increasing channel sequence."""


class KeyPolicyError(MetadataError):
    """Key rotation/revocation policy failure."""


SCHEMA_VERSION = 1
PRODUCT = "factorix"
KINDS = ("release", "channel")
CHANNELS = ("staging", "stable")
PLATFORMS = ("linux/amd64", "windows/amd64")
ACTIONS = ("publish", "promote", "withdraw")
KEY_STATUSES = ("active", "retired", "revoked")

MAX_DOCUMENT_BYTES = 256 * 1024
MAX_KEYRING_BYTES = 64 * 1024
MAX_KEY_FILE_BYTES = 16 * 1024
MAX_STRING = 512
MAX_KEYS = 32
MAX_ARTIFACT_BYTES = 32 * 1024**3
MAX_SEQUENCE = 2**31 - 1
MAX_CONFIG_SCHEMA = 1_000_000
MAX_VALIDITY = timedelta(days=397)
CLOCK_SKEW = timedelta(minutes=5)

SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
KEY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ARTIFACT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip")
OCI_REF_RE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,191}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,127})")
OCI_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
UTC_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)")

SHARED_FIELDS = (
    "schema_version",
    "kind",
    "product",
    "version",
    "channel",
    "sequence",
    "issued_at",
    "expires_at",
    "source_commit",
    "platform",
    "artifact",
    "oci",
    "compatibility",
)
CHANNEL_EXTRA_FIELDS = ("action", "withdrawn_version", "release_metadata_sha256")
TARGET_FIELDS = ("version", "source_commit", "platform", "artifact", "oci", "compatibility")


def _require_crypto() -> None:
    if _CRYPTO_IMPORT_ERROR is not None:
        raise CryptoBackendError("cryptography Ed25519 backend is required for signed channel metadata") from _CRYPTO_IMPORT_ERROR


def canonical_json_bytes(value: Any) -> bytes:
    """Return the exact canonical UTF-8 bytes used for signing and hashing."""
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return text.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise MetadataError("Value cannot be encoded as canonical JSON") from exc


def _reject_constant(value: str) -> Any:
    raise MetadataError(f"Non-finite JSON number is not allowed: {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise MetadataError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def parse_json_strict(raw: bytes, *, max_bytes: int = MAX_DOCUMENT_BYTES, require_canonical: bool = False) -> Any:
    """Parse JSON rejecting duplicate keys, non-finite numbers and oversized input."""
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
        value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except MetadataError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise MetadataError("Malformed JSON document") from exc
    if require_canonical and data != canonical_json_bytes(value):
        raise MetadataError("JSON document is not in canonical form")
    return value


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


def _resolve_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise MetadataError("now must be a timezone-aware datetime")
    return now.astimezone(timezone.utc)


def _expect_dict(value: Any, required: set[str] | tuple[str, ...], optional: set[str] | tuple[str, ...] = (), label: str = "object") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MetadataError(f"{label} must be an object")
    required = set(required)
    allowed = required | set(optional)
    keys = set(value.keys())
    missing = required - keys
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


def validate_key_id(value: Any, label: str = "key id") -> str:
    return _expect_str(value, label, max_len=64, pattern=KEY_ID_RE)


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


def validate_oci(value: Any) -> dict[str, Any]:
    oci = _expect_dict(value, {"reference", "digest"}, label="oci")
    _expect_str(oci["reference"], "oci.reference", max_len=256, pattern=OCI_REF_RE)
    _expect_str(oci["digest"], "oci.digest", max_len=71, pattern=OCI_DIGEST_RE)
    return oci


def validate_compatibility(value: Any) -> dict[str, Any]:
    compatibility = _expect_dict(value, {"minimum_agent", "minimum_config_schema"}, label="compatibility")
    _expect_version(compatibility["minimum_agent"], "compatibility.minimum_agent")
    _expect_int(compatibility["minimum_config_schema"], "compatibility.minimum_config_schema", minimum=1, maximum=MAX_CONFIG_SCHEMA)
    return compatibility


def validate_key_policy(value: Any) -> dict[str, Any]:
    policy = _expect_dict(value, {"previous_key_id", "revoked_key_ids"}, label="key_policy")
    if policy["previous_key_id"] is not None:
        validate_key_id(policy["previous_key_id"], "key_policy.previous_key_id")
    revoked = policy["revoked_key_ids"]
    if not isinstance(revoked, list) or len(revoked) > MAX_KEYS:
        raise MetadataError("key_policy.revoked_key_ids must be a bounded list")
    seen: set[str] = set()
    for index, item in enumerate(revoked):
        validate_key_id(item, f"key_policy.revoked_key_ids[{index}]")
        if item in seen:
            raise MetadataError("key_policy.revoked_key_ids contains a duplicate")
        seen.add(item)
    return policy


def make_key_policy(previous_key_id: str | None = None, revoked_key_ids: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
    if previous_key_id is not None:
        validate_key_id(previous_key_id, "previous_key_id")
    keys = sorted(set(revoked_key_ids))
    policy = {"previous_key_id": previous_key_id, "revoked_key_ids": keys}
    validate_key_policy(policy)
    return policy


def validate_payload(payload: Any, *, expected_kind: str | None = None) -> str:
    """Validate static schema fields without trusting any signature or time."""
    if not isinstance(payload, dict):
        raise MetadataError("Metadata payload must be an object")
    kind = payload.get("kind")
    if kind not in KINDS:
        raise MetadataError("Unsupported metadata kind")
    if expected_kind is not None and kind != expected_kind:
        raise MetadataError(f"Expected {expected_kind} metadata, got {kind}")
    fields = set(SHARED_FIELDS) | (set(CHANNEL_EXTRA_FIELDS) if kind == "channel" else set())
    _expect_dict(payload, fields, optional=("key_policy",), label=f"{kind} metadata")
    _expect_int(payload["schema_version"], "schema_version", minimum=SCHEMA_VERSION, maximum=SCHEMA_VERSION)
    if payload["product"] != PRODUCT:
        raise MetadataError("Unsupported product")
    _expect_str(payload["channel"], "channel", max_len=32)
    if payload["channel"] not in CHANNELS:
        raise MetadataError("Unsupported channel")
    _expect_int(payload["sequence"], "sequence", minimum=1, maximum=MAX_SEQUENCE)
    issued = parse_utc_timestamp(payload["issued_at"], "issued_at")
    expires = parse_utc_timestamp(payload["expires_at"], "expires_at")
    if expires <= issued or expires - issued > MAX_VALIDITY:
        raise MetadataError("Metadata validity window is invalid or exceeds the maximum")
    if "key_policy" in payload:
        validate_key_policy(payload["key_policy"])

    if kind == "release":
        _validate_target_fields(payload)
        return kind

    action = payload["action"]
    if action not in ACTIONS:
        raise MetadataError("Unsupported channel action")
    if action == "withdraw":
        _expect_version(payload["withdrawn_version"], "withdrawn_version")
        for field in (*TARGET_FIELDS, "release_metadata_sha256"):
            if payload[field] is not None:
                raise MetadataError(f"Withdraw metadata must not include {field}")
    else:
        if payload["withdrawn_version"] is not None:
            raise MetadataError("Active channel metadata must not include withdrawn_version")
        if not isinstance(payload["release_metadata_sha256"], str) or not SHA256_RE.fullmatch(payload["release_metadata_sha256"]):
            raise MetadataError("Invalid release_metadata_sha256")
        _validate_target_fields(payload)
    return kind


def _validate_target_fields(payload: dict[str, Any]) -> None:
    _expect_version(payload["version"], "version")
    _expect_str(payload["source_commit"], "source_commit", max_len=40, pattern=COMMIT_RE)
    _expect_str(payload["platform"], "platform", max_len=32)
    if payload["platform"] not in PLATFORMS:
        raise MetadataError("Unsupported platform")
    validate_artifact(payload["artifact"])
    validate_oci(payload["oci"])
    validate_compatibility(payload["compatibility"])


def target_from_release(payload: Mapping[str, Any]) -> dict[str, Any]:
    if payload.get("kind") != "release":
        raise MetadataError("Expected release metadata")
    return {field: payload[field] for field in TARGET_FIELDS}


def make_release_payload(
    *,
    version: str,
    channel: str,
    sequence: int,
    source_commit: str,
    platform: str,
    artifact_name: str,
    artifact_length: int,
    artifact_sha256: str,
    oci_reference: str,
    oci_digest: str,
    minimum_agent: str,
    minimum_config_schema: int,
    issued_at: datetime,
    expires_at: datetime,
    key_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "release",
        "product": PRODUCT,
        "version": version,
        "channel": channel,
        "sequence": sequence,
        "issued_at": format_utc(issued_at),
        "expires_at": format_utc(expires_at),
        "source_commit": source_commit,
        "platform": platform,
        "artifact": {"name": artifact_name, "length": artifact_length, "sha256": artifact_sha256},
        "oci": {"reference": oci_reference, "digest": oci_digest},
        "compatibility": {"minimum_agent": minimum_agent, "minimum_config_schema": minimum_config_schema},
    }
    if key_policy is not None:
        payload["key_policy"] = dict(key_policy)
    validate_payload(payload, expected_kind="release")
    return payload


def make_channel_payload(
    *,
    action: str,
    channel: str,
    sequence: int,
    issued_at: datetime,
    expires_at: datetime,
    release_target: Mapping[str, Any] | None = None,
    withdrawn_version: str | None = None,
    release_metadata_sha256: str | None = None,
    key_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "channel",
        "product": PRODUCT,
        "channel": channel,
        "sequence": sequence,
        "issued_at": format_utc(issued_at),
        "expires_at": format_utc(expires_at),
        "action": action,
        "withdrawn_version": withdrawn_version,
        "release_metadata_sha256": release_metadata_sha256,
    }
    if action == "withdraw":
        for field in TARGET_FIELDS:
            payload[field] = None
    else:
        if not isinstance(release_target, Mapping):
            raise MetadataError("Active channel metadata requires a release target")
        for field in TARGET_FIELDS:
            if field not in release_target:
                raise MetadataError(f"Release target is missing {field}")
            payload[field] = release_target[field]
    if key_policy is not None:
        payload["key_policy"] = dict(key_policy)
    validate_payload(payload, expected_kind="channel")
    return payload


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: Any, length: int, label: str) -> bytes:
    if not isinstance(text, str) or not (1 <= len(text) <= 256) or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise MetadataError(f"Invalid {label} encoding")
    padded = text + "=" * (-len(text) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError) as exc:
        raise MetadataError(f"Invalid {label} encoding") from exc
    if len(raw) != length:
        raise MetadataError(f"Invalid {label} length")
    return raw


def _decode_key_material(value: Any, length: int, label: str) -> bytes:
    if isinstance(value, bytes):
        if len(value) == length:
            return value
        try:
            value = value.decode("ascii")
        except UnicodeDecodeError as exc:
            raise MetadataError(f"Invalid {label}") from exc
    if not isinstance(value, str):
        raise MetadataError(f"Invalid {label}")
    text = value.strip()
    if len(text) == length * 2 and re.fullmatch(r"[0-9a-fA-F]+", text):
        return bytes.fromhex(text)
    if not re.fullmatch(r"[A-Za-z0-9+/_-]+={0,2}", text):
        raise MetadataError(f"Invalid {label}")
    padded = text + "=" * (-len(text) % 4)
    try:
        if "-" in text or "_" in text:
            raw = base64.urlsafe_b64decode(padded)
        else:
            raw = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MetadataError(f"Invalid {label}") from exc
    if len(raw) != length:
        raise MetadataError(f"Invalid {label}")
    return raw


def parse_public_key(value: Any) -> Any:
    _require_crypto()
    if isinstance(value, Ed25519PublicKey):
        return value
    if isinstance(value, str) and "-----BEGIN PUBLIC KEY-----" in value:
        try:
            key = serialization.load_pem_public_key(value.encode("ascii"))
        except Exception as exc:
            raise KeyPolicyError("Malformed Ed25519 public key") from exc
        if not isinstance(key, Ed25519PublicKey):
            raise KeyPolicyError("Public key is not Ed25519")
        return key
    raw = _decode_key_material(value, 32, "public key")
    try:
        return Ed25519PublicKey.from_public_bytes(raw)
    except Exception as exc:
        raise KeyPolicyError("Malformed Ed25519 public key") from exc


def parse_private_key(value: Any) -> Any:
    _require_crypto()
    if isinstance(value, Ed25519PrivateKey):
        return value
    raw_input: bytes
    if isinstance(value, str):
        raw_input = value.encode("utf-8")
    elif isinstance(value, (bytes, bytearray)):
        raw_input = bytes(value)
    else:
        raise KeyPolicyError("Invalid Ed25519 private key")
    if b"-----BEGIN PRIVATE KEY-----" in raw_input:
        try:
            key = serialization.load_pem_private_key(raw_input, password=None)
        except Exception as exc:
            raise KeyPolicyError("Malformed Ed25519 private key") from exc
        if not isinstance(key, Ed25519PrivateKey):
            raise KeyPolicyError("Private key is not Ed25519")
        return key
    raw = _decode_key_material(raw_input, 32, "private key")
    try:
        return Ed25519PrivateKey.from_private_bytes(raw)
    except Exception as exc:
        raise KeyPolicyError("Malformed Ed25519 private key") from exc


def load_private_key_file(path: Path) -> Any:
    p = Path(path)
    if p.is_symlink():
        raise KeyPolicyError("Signing key path must not be a symlink")
    try:
        data = p.read_bytes()
    except OSError as exc:
        raise KeyPolicyError("Unable to read signing key") from exc
    if not data or len(data) > MAX_KEY_FILE_BYTES:
        raise KeyPolicyError("Signing key file is empty or exceeds its size bound")
    return parse_private_key(data)


def public_key_raw_hex(public_key: Any) -> str:
    _require_crypto()
    key = parse_public_key(public_key)
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


@dataclass(frozen=True)
class TrustedKey:
    key_id: str
    public_key: Any
    status: str = "active"


@dataclass(frozen=True)
class Keyring:
    keys: Mapping[str, TrustedKey]

    @classmethod
    def from_keys(cls, entries: Mapping[str, Any]) -> "Keyring":
        _require_crypto()
        if not isinstance(entries, Mapping) or not (1 <= len(entries) <= MAX_KEYS):
            raise KeyPolicyError("Keyring must contain between 1 and 32 keys")
        keys: dict[str, TrustedKey] = {}
        for key_id, value in entries.items():
            validated_id = validate_key_id(key_id, "keyring key id")
            if isinstance(value, TrustedKey):
                if value.key_id != validated_id:
                    raise KeyPolicyError("Keyring entry id mismatch")
                status = value.status
                public = parse_public_key(value.public_key)
            elif isinstance(value, Mapping):
                entry = _expect_dict(dict(value), {"public_key"}, optional=("status",), label=f"key {validated_id}")
                status = entry.get("status", "active")
                public = parse_public_key(entry["public_key"])
            else:
                status = "active"
                public = parse_public_key(value)
            if status not in KEY_STATUSES:
                raise KeyPolicyError(f"Unsupported key status for {validated_id}")
            keys[validated_id] = TrustedKey(validated_id, public, status)
        return cls(keys)

    @classmethod
    def single(cls, key_id: str, public_key: Any, status: str = "active") -> "Keyring":
        return cls.from_keys({key_id: {"public_key": public_key, "status": status}})

    def get(self, key_id: str) -> TrustedKey | None:
        return self.keys.get(key_id)


def _coerce_keyring(value: Keyring | Mapping[str, Any]) -> Keyring:
    if isinstance(value, Keyring):
        return value
    if isinstance(value, Mapping):
        return Keyring.from_keys(value)
    raise KeyPolicyError("A pinned Keyring or key mapping is required")


def load_keyring(path: Path) -> Keyring:
    p = Path(path)
    if p.is_symlink():
        raise KeyPolicyError("Keyring path must not be a symlink")
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise KeyPolicyError("Unable to read keyring") from exc
    data = parse_json_strict(raw, max_bytes=MAX_KEYRING_BYTES)
    data = _expect_dict(data, {"schema_version", "keys"}, label="keyring")
    _expect_int(data["schema_version"], "keyring schema_version", minimum=1, maximum=1)
    if not isinstance(data["keys"], dict):
        raise KeyPolicyError("Keyring keys must be an object")
    return Keyring.from_keys(data["keys"])


def read_metadata_file(path: Path) -> bytes:
    p = Path(path)
    if p.is_symlink():
        raise MetadataError("Metadata file must not be a symlink")
    try:
        data = p.read_bytes()
    except OSError as exc:
        raise MetadataError("Unable to read metadata file") from exc
    if not data or len(data) > MAX_DOCUMENT_BYTES:
        raise MetadataError("Metadata file is empty or exceeds its size bound")
    return data


def sign_payload(
    payload: Mapping[str, Any],
    private_key: Any,
    key_id: str,
    *,
    keyring: Keyring | Mapping[str, Any] | None = None,
) -> bytes:
    _require_crypto()
    validate_payload(payload)
    validated_key_id = validate_key_id(key_id)
    policy = payload.get("key_policy")
    if policy is not None and validated_key_id in policy["revoked_key_ids"]:
        raise KeyPolicyError("Metadata cannot be signed by a key it revokes")
    private = parse_private_key(private_key)
    public = private.public_key()
    public_raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    if keyring is not None:
        pinned = _coerce_keyring(keyring).get(validated_key_id)
        if pinned is None:
            raise KeyPolicyError("Signing key id is not present in the pinned keyring")
        if pinned.status != "active":
            raise KeyPolicyError("Signing key is not active")
        expected_raw = pinned.public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        if public_raw != expected_raw:
            raise KeyPolicyError("Signing key does not match the pinned public key")
    message = canonical_json_bytes(payload)
    signature = private.sign(message)
    if len(signature) != 64:
        raise SignatureError("Unexpected Ed25519 signature length")
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "payload": payload,
        "signature": {
            "algorithm": "ed25519",
            "key_id": validated_key_id,
            "value": _b64url_encode(signature),
        },
    }
    return canonical_json_bytes(envelope)


@dataclass(frozen=True)
class VerifiedDocument:
    payload: dict[str, Any]
    key_id: str
    status: str
    raw: bytes
    sha256: str
    canonical_payload: bytes


def _check_transition(previous: VerifiedDocument, payload: dict[str, Any], key_id: str) -> None:
    if previous.payload["kind"] != payload["kind"]:
        raise MetadataError("Mixed metadata kinds cannot form a transition")
    if payload["kind"] != "channel":
        return
    if previous.payload["product"] != payload["product"] or previous.payload["channel"] != payload["channel"]:
        raise MetadataError("Mixed metadata: channel/product mismatch in sequence history")
    if payload["sequence"] <= previous.payload["sequence"]:
        raise SequenceError("Channel metadata sequence rollback or non-increasing sequence rejected")
    if key_id != previous.key_id:
        policy = payload.get("key_policy") or {}
        if policy.get("previous_key_id") != previous.key_id:
            raise KeyPolicyError("Key rotation requires key_policy.previous_key_id to name the previous key")
    previous_revoked = set((previous.payload.get("key_policy") or {}).get("revoked_key_ids", []))
    current_revoked = set((payload.get("key_policy") or {}).get("revoked_key_ids", []))
    if not previous_revoked <= current_revoked:
        raise KeyPolicyError("Key revocation list cannot shrink")
    if payload["action"] == "withdraw":
        if previous.payload["action"] == "withdraw":
            if payload["withdrawn_version"] != previous.payload["withdrawn_version"]:
                raise MetadataError("Withdrawal version mismatch")
        elif payload["withdrawn_version"] != previous.payload["version"]:
            raise MetadataError("Withdrawal version does not match the active release")
    elif previous.payload["action"] != "withdraw" and previous.payload["version"] == payload["version"]:
        for field in ("source_commit", "platform", "artifact", "oci", "compatibility"):
            if previous.payload[field] != payload[field]:
                raise MetadataError(f"Immutable release target mismatch for {field}")


def verify_signed_document(
    raw: bytes,
    *,
    keyring: Keyring | Mapping[str, Any],
    now: datetime | None = None,
    expected_kind: str | None = None,
    expected_product: str = PRODUCT,
    expected_channel: str | None = None,
    expected_platform: str | None = None,
    expected_version: str | None = None,
    expected_artifact_sha256: str | None = None,
    expected_oci_digest: str | None = None,
    previous: bytes | VerifiedDocument | None = None,
    allow_expired: bool = False,
) -> VerifiedDocument:
    """Verify an envelope strictly; never falls back to unsigned/checksum-only data."""
    _require_crypto()
    kr = _coerce_keyring(keyring)
    now_dt = _resolve_now(now)
    if not isinstance(raw, (bytes, bytearray)):
        raise MetadataError("Signed metadata must be bytes")
    data = bytes(raw)
    envelope = parse_json_strict(data, require_canonical=True)
    envelope = _expect_dict(envelope, {"schema_version", "payload", "signature"}, label="signed metadata envelope")
    _expect_int(envelope["schema_version"], "envelope schema_version", minimum=SCHEMA_VERSION, maximum=SCHEMA_VERSION)
    signature_obj = _expect_dict(envelope["signature"], {"algorithm", "key_id", "value"}, label="signature")
    _expect_str(signature_obj["algorithm"], "signature.algorithm")
    if signature_obj["algorithm"] != "ed25519":
        raise SignatureError("Unsupported signature algorithm")
    key_id = validate_key_id(signature_obj["key_id"], "signature.key_id")
    signature_bytes = _b64url_decode(signature_obj["value"], 64, "signature")
    payload = envelope["payload"]
    kind = validate_payload(payload, expected_kind=expected_kind)
    trusted = kr.get(key_id)
    if trusted is None:
        raise SignatureError("Signed metadata uses an untrusted signing key")
    if trusted.status == "revoked":
        raise KeyPolicyError("Signed metadata uses a revoked signing key")
    if trusted.status not in {"active", "retired"}:
        raise KeyPolicyError("Signed metadata uses a key with unsupported status")
    message = canonical_json_bytes(payload)
    try:
        trusted.public_key.verify(signature_bytes, message)
    except InvalidSignature as exc:
        raise SignatureError("Ed25519 signature verification failed") from exc
    except Exception as exc:
        raise SignatureError("Ed25519 signature verification failed") from exc

    policy = payload.get("key_policy")
    if policy is not None and key_id in policy["revoked_key_ids"]:
        raise KeyPolicyError("Metadata is signed by a key it revokes")
    if payload["product"] != expected_product:
        raise MetadataError("Product mismatch")
    if expected_channel is not None and payload["channel"] != expected_channel:
        raise MetadataError("Channel mismatch")
    if kind == "channel" and payload["action"] == "withdraw":
        actual_version = payload["withdrawn_version"]
        actual_platform = None
        actual_artifact_sha = None
        actual_oci_digest = None
    else:
        actual_version = payload["version"]
        actual_platform = payload["platform"]
        actual_artifact_sha = payload["artifact"]["sha256"]
        actual_oci_digest = payload["oci"]["digest"]
    if expected_version is not None and actual_version != expected_version:
        raise MetadataError("Version mismatch")
    if expected_platform is not None and actual_platform != expected_platform:
        raise MetadataError("Platform mismatch")
    if expected_artifact_sha256 is not None and actual_artifact_sha != expected_artifact_sha256:
        raise MetadataError("Artifact digest mismatch")
    if expected_oci_digest is not None and actual_oci_digest != expected_oci_digest:
        raise MetadataError("OCI digest mismatch")

    issued = parse_utc_timestamp(payload["issued_at"], "issued_at")
    expires = parse_utc_timestamp(payload["expires_at"], "expires_at")
    if issued > now_dt + CLOCK_SKEW:
        raise MetadataError("Metadata was issued in the future")
    if not allow_expired and now_dt >= expires:
        raise MetadataError("Metadata has expired")

    if previous is not None:
        if isinstance(previous, VerifiedDocument):
            previous_doc = previous
        else:
            previous_doc = verify_signed_document(previous, keyring=kr, now=now_dt, expected_kind="channel", allow_expired=True)
        _check_transition(previous_doc, payload, key_id)

    return VerifiedDocument(
        payload=payload,
        key_id=key_id,
        status=trusted.status,
        raw=data,
        sha256=hashlib.sha256(data).hexdigest(),
        canonical_payload=message,
    )


def verify_release_pair(
    channel_raw: bytes,
    release_raw: bytes | None,
    *,
    keyring: Keyring | Mapping[str, Any],
    now: datetime | None = None,
    expected_channel: str | None = None,
    expected_version: str | None = None,
    expected_platform: str | None = None,
    expected_artifact_sha256: str | None = None,
    expected_oci_digest: str | None = None,
    previous_channel: bytes | VerifiedDocument | None = None,
    allow_expired: bool = False,
) -> tuple[VerifiedDocument, VerifiedDocument | None]:
    channel_doc = verify_signed_document(
        channel_raw,
        keyring=keyring,
        now=now,
        expected_kind="channel",
        expected_channel=expected_channel,
        expected_version=expected_version,
        expected_platform=expected_platform,
        expected_artifact_sha256=expected_artifact_sha256,
        expected_oci_digest=expected_oci_digest,
        previous=previous_channel,
        allow_expired=allow_expired,
    )
    payload = channel_doc.payload
    if payload["action"] == "withdraw":
        if release_raw is not None:
            raise MetadataError("Withdraw metadata must not reference release metadata")
        return channel_doc, None
    if release_raw is None:
        raise MetadataError("Active channel metadata requires signed release metadata")
    release_doc = verify_signed_document(
        release_raw,
        keyring=keyring,
        now=now,
        expected_kind="release",
        expected_channel=payload["channel"],
        expected_version=payload["version"],
        expected_platform=payload["platform"],
        expected_artifact_sha256=payload["artifact"]["sha256"],
        expected_oci_digest=payload["oci"]["digest"],
        allow_expired=allow_expired,
    )
    if not isinstance(release_raw, (bytes, bytearray)) or hashlib.sha256(bytes(release_raw)).hexdigest() != payload["release_metadata_sha256"]:
        raise MetadataError("Release metadata digest mismatch")
    for field in ("product", "channel", "sequence", "version", "source_commit", "platform", "artifact", "oci", "compatibility"):
        if release_doc.payload[field] != payload[field]:
            raise MetadataError(f"Mixed metadata: {field} mismatch between channel and release metadata")
    return channel_doc, release_doc


def verify_artifact_bytes(raw: bytes, payload: Mapping[str, Any]) -> str:
    if payload.get("kind") == "channel" and payload.get("action") == "withdraw":
        raise MetadataError("Withdraw metadata has no artifact")
    artifact = payload.get("artifact")
    validate_artifact(artifact)
    if not isinstance(raw, (bytes, bytearray)):
        raise MetadataError("Artifact payload must be bytes")
    data = bytes(raw)
    if len(data) != artifact["length"]:
        raise MetadataError("Artifact length mismatch")
    observed = hashlib.sha256(data).hexdigest()
    if observed != artifact["sha256"]:
        raise MetadataError("Artifact digest mismatch")
    return observed
