"""Pure bounded codec for the machine Live WSS protocol (P0.2 §8 / master IV.1).

Defensive parsing only: no framework, database, filesystem, network, auth, TLS, or session
state machine/wiring. Transport/auth layers own TLS/fingerprint pinning, Bearer/peer/tenant/
role/trust/scope checks, cross-process session fencing, and permission rechecks. Self-declared
IDs in JSON are shape-validated only and never authenticate a peer.

Authoritative latest-state ordering evidence is ``(epoch, received_time, source_sequence,
event_uid)`` matching ``latest_state._order_key``/SQL; ``frame_seq`` is separate and resets per
session. ``received_time`` and ``acquired_at`` are distinct required UTC wire timestamps:
received_time is the ordering timestamp; acquired_at is freshness/provenance evidence.
Timestamp syntax/timezone are validated here; wall-clock/future-skew checks belong to runtime.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

PROTOCOL_VERSION = 1

# P0.2 §8 / IV.1 initial bounds.
DEFAULT_FLUSH_INTERVAL_MS = 250
DEFAULT_MAX_FRAME_BYTES = 256 * 1024
DEFAULT_MAX_ITEMS_PER_FRAME = 250
DEFAULT_MAX_IN_FLIGHT_FRAMES = 2
DEFAULT_MAX_SNAPSHOT_ITEMS = 5_000
DEFAULT_MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_SNAPSHOT_CHUNKS = 200
DEFAULT_SNAPSHOT_TTL_MS = 60_000
DEFAULT_MAX_CREDIT_ITEMS = 250
DEFAULT_MAX_CREDIT_BYTES = 256 * 1024
DEFAULT_MAX_PAYLOAD_DEPTH = 20
DEFAULT_MAX_JSON_DEPTH = 16
DEFAULT_MAX_JSON_KEYS = 256
DEFAULT_MAX_JSON_LIST = 512
DEFAULT_MAX_STRING_BYTES = 8192
DEFAULT_MAX_ID_BYTES = 128
DEFAULT_MAX_FIELD_PATH_BYTES = 256
DEFAULT_MAX_EVENT_UID_BYTES = 256
DEFAULT_MAX_CAPABILITIES = 32
DEFAULT_MAX_CAPABILITY_BYTES = 64
DEFAULT_MAX_SCOPE_IDS = 4096

LIVE_SOURCE_KINDS = frozenset({"signal", "model"})
LIVE_QUALITIES = frozenset({"GOOD", "UNCERTAIN", "BAD"})
MAX_INT64 = 2**63 - 1
MIN_INT64 = -(2**63)
_UTC_MIN = datetime.min.replace(tzinfo=timezone.utc)
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:[Zz]|[+-]\d{2}:\d{2})$"
)
SESSION_LIMIT_FIELDS = (
    "max_frame_bytes",
    "max_items_per_frame",
    "max_in_flight_frames",
    "max_snapshot_items",
    "max_snapshot_bytes",
    "max_snapshot_chunks",
    "snapshot_ttl_ms",
    "max_credit_items",
    "max_credit_bytes",
)


class ErrorCode(StrEnum):
    INVALID_FRAME_TYPE = "INVALID_FRAME_TYPE"
    INVALID_UTF8 = "INVALID_UTF8"
    FRAME_TOO_LARGE = "FRAME_TOO_LARGE"
    INVALID_JSON = "INVALID_JSON"
    DUPLICATE_JSON_KEY = "DUPLICATE_JSON_KEY"
    NON_FINITE_NUMBER = "NON_FINITE_NUMBER"
    PAYLOAD_TOO_DEEP = "PAYLOAD_TOO_DEEP"
    PAYLOAD_TOO_WIDE = "PAYLOAD_TOO_WIDE"
    STRING_TOO_LONG = "STRING_TOO_LONG"
    INVALID_ID = "INVALID_ID"
    INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
    MISSING_FIELD = "MISSING_FIELD"
    UNKNOWN_FIELD = "UNKNOWN_FIELD"
    INVALID_FIELD = "INVALID_FIELD"
    VALUE_OUT_OF_RANGE = "VALUE_OUT_OF_RANGE"
    UNSUPPORTED_PROTOCOL_VERSION = "UNSUPPORTED_PROTOCOL_VERSION"
    UNKNOWN_MESSAGE_TYPE = "UNKNOWN_MESSAGE_TYPE"
    ITEMS_LIMIT_EXCEEDED = "ITEMS_LIMIT_EXCEEDED"
    INVALID_LIMITS = "INVALID_LIMITS"
    LIMITS_EXCEEDED = "LIMITS_EXCEEDED"
    UNSUPPORTED_SOURCE_KIND = "UNSUPPORTED_SOURCE_KIND"
    INVALID_QUALITY = "INVALID_QUALITY"
    CHUNK_HASH_MISMATCH = "CHUNK_HASH_MISMATCH"
    MANIFEST_MISMATCH = "MANIFEST_MISMATCH"
    SNAPSHOT_NOT_ACTIVE = "SNAPSHOT_NOT_ACTIVE"
    SNAPSHOT_EXPIRED = "SNAPSHOT_EXPIRED"
    SNAPSHOT_MISMATCH = "SNAPSHOT_MISMATCH"
    SNAPSHOT_INCOMPLETE = "SNAPSHOT_INCOMPLETE"
    SNAPSHOT_LIMIT_EXCEEDED = "SNAPSHOT_LIMIT_EXCEEDED"
    SNAPSHOT_SCOPE_MISMATCH = "SNAPSHOT_SCOPE_MISMATCH"
    CHUNK_INDEX_OUT_OF_RANGE = "CHUNK_INDEX_OUT_OF_RANGE"
    CHUNK_HASH_CONFLICT = "CHUNK_HASH_CONFLICT"
    REVISION_MISMATCH = "REVISION_MISMATCH"


class LiveProtocolError(ValueError):
    """Stable, secret-free protocol rejection."""

    def __init__(self, code: str, message: str, *, field_name: str | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.field_name = field_name


def _fail(code: ErrorCode, message: str, field: str | None = None) -> LiveProtocolError:
    return LiveProtocolError(code, message, field_name=field)


class LiveMessageType(StrEnum):
    HELLO = "HELLO"
    ACCEPT = "ACCEPT"
    SNAPSHOT_BEGIN = "SNAPSHOT_BEGIN"
    SNAPSHOT_CHUNK = "SNAPSHOT_CHUNK"
    SNAPSHOT_END = "SNAPSHOT_END"
    DELTA = "DELTA"
    OBSERVED = "OBSERVED"
    LIVE_ACK = "LIVE_ACK"
    CREDIT = "CREDIT"
    RESYNC_REQUIRED = "RESYNC_REQUIRED"
    PING = "PING"
    PONG = "PONG"


_MESSAGE_TYPES = frozenset(item.value for item in LiveMessageType)
_ACK_KINDS = frozenset({"APPLIED", "STAGED", "DUPLICATE", "REJECTED"})


class AckKind(StrEnum):
    """Explicit live-frame confirmation kind; never durable history coverage."""

    APPLIED = "APPLIED"
    STAGED = "STAGED"
    DUPLICATE = "DUPLICATE"
    REJECTED = "REJECTED"


@dataclass(frozen=True, slots=True)
class LiveSessionLimits:
    """Resource limits negotiated in ACCEPT (wire fields)."""

    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES
    max_items_per_frame: int = DEFAULT_MAX_ITEMS_PER_FRAME
    max_in_flight_frames: int = DEFAULT_MAX_IN_FLIGHT_FRAMES
    max_snapshot_items: int = DEFAULT_MAX_SNAPSHOT_ITEMS
    max_snapshot_bytes: int = DEFAULT_MAX_SNAPSHOT_BYTES
    max_snapshot_chunks: int = DEFAULT_MAX_SNAPSHOT_CHUNKS
    snapshot_ttl_ms: int = DEFAULT_SNAPSHOT_TTL_MS
    max_credit_items: int = DEFAULT_MAX_CREDIT_ITEMS
    max_credit_bytes: int = DEFAULT_MAX_CREDIT_BYTES

    def to_dict(self) -> dict[str, int]:
        return {name: int(getattr(self, name)) for name in SESSION_LIMIT_FIELDS}


@dataclass(frozen=True, slots=True)
class LiveProtocolLimits:
    """Local codec bounds plus the local ceiling for negotiated session limits."""

    session: LiveSessionLimits = field(default_factory=LiveSessionLimits)
    max_payload_depth: int = DEFAULT_MAX_PAYLOAD_DEPTH
    max_json_depth: int = DEFAULT_MAX_JSON_DEPTH
    max_json_keys: int = DEFAULT_MAX_JSON_KEYS
    max_json_list: int = DEFAULT_MAX_JSON_LIST
    max_string_bytes: int = DEFAULT_MAX_STRING_BYTES
    max_id_bytes: int = DEFAULT_MAX_ID_BYTES
    max_field_path_bytes: int = DEFAULT_MAX_FIELD_PATH_BYTES
    max_event_uid_bytes: int = DEFAULT_MAX_EVENT_UID_BYTES
    max_capabilities: int = DEFAULT_MAX_CAPABILITIES
    max_capability_bytes: int = DEFAULT_MAX_CAPABILITY_BYTES
    max_scope_ids: int = DEFAULT_MAX_SCOPE_IDS


DEFAULT_LIMITS = LiveProtocolLimits()


@dataclass(frozen=True, slots=True)
class LiveOrderEvidence:
    """Authoritative latest-state ordering evidence (matches latest_state._order_key)."""

    epoch: int
    received_time: datetime | None
    source_sequence: int | None
    event_uid: str


def live_ordering_key(evidence: LiveOrderEvidence) -> tuple[int, datetime, int, str]:
    """Exact latest_state comparator tuple: (epoch, received_time, seq_or_-1, event_uid_or_empty)."""
    received = evidence.received_time
    if received is None:
        moment = _UTC_MIN
    elif received.tzinfo is None:
        raise ValueError("received_time must be timezone-aware")
    else:
        moment = received.astimezone(timezone.utc)
    seq = int(evidence.source_sequence) if evidence.source_sequence is not None else -1
    return (int(evidence.epoch), moment, seq, str(evidence.event_uid or ""))


def _format_ts(value: datetime) -> str:
    moment = value.astimezone(timezone.utc)
    if moment.microsecond % 1000 == 0:
        return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond:06d}Z"


@dataclass(frozen=True, slots=True)
class LiveSample:
    source_kind: str
    source_id: str
    source_epoch: int
    sample_seq: int | None
    event_uid: str
    source_time: datetime | None
    received_time: datetime
    acquired_at: datetime
    value: Any
    quality: str
    field_path: str | None = None

    @property
    def order_evidence(self) -> LiveOrderEvidence:
        return LiveOrderEvidence(
            epoch=self.source_epoch,
            received_time=self.received_time,
            source_sequence=self.sample_seq,
            event_uid=self.event_uid,
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "source_epoch": self.source_epoch,
            "sample_seq": self.sample_seq,
            "event_uid": self.event_uid,
            "source_time": _format_ts(self.source_time) if self.source_time is not None else None,
            "received_time": _format_ts(self.received_time),
            "acquired_at": _format_ts(self.acquired_at),
            "value": self.value,
            "quality": self.quality,
        }
        if self.field_path is not None:
            payload["field_path"] = self.field_path
        return payload


def sample_ordering_key(sample: LiveSample) -> tuple[int, datetime, int, str]:
    return live_ordering_key(sample.order_evidence)


def is_newer_sample(incoming: LiveSample, current: LiveSample) -> bool:
    return sample_ordering_key(incoming) > sample_ordering_key(current)


@dataclass(frozen=True, slots=True)
class SnapshotScope:
    tenant_id: str
    origin_installation_id: str
    source_kinds: tuple[str, ...]
    resource_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "origin_installation_id": self.origin_installation_id,
            "source_kinds": list(self.source_kinds),
            "resource_ids": list(self.resource_ids),
        }


@dataclass(frozen=True, slots=True)
class SnapshotManifest:
    total_items: int
    chunk_count: int
    content_hash: str
    counts_by_kind: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_items": self.total_items,
            "chunk_count": self.chunk_count,
            "content_hash": self.content_hash,
            "counts_by_kind": dict(sorted(self.counts_by_kind.items())),
        }


@dataclass(frozen=True, slots=True)
class Hello:
    catalog_rev: int
    policy_rev: int
    capabilities: tuple[str, ...] = ()
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.HELLO.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "catalog_rev": self.catalog_rev,
            "policy_rev": self.policy_rev,
            "capabilities": list(self.capabilities),
        }


@dataclass(frozen=True, slots=True)
class Accept:
    session: str
    catalog_rev: int
    policy_rev: int
    capabilities: tuple[str, ...]
    limits: LiveSessionLimits
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.ACCEPT.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "catalog_rev": self.catalog_rev,
            "policy_rev": self.policy_rev,
            "capabilities": list(self.capabilities),
            "limits": self.limits.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class SnapshotBegin:
    session: str
    snapshot_id: str
    generation: str
    catalog_rev: int
    policy_rev: int
    scope: SnapshotScope
    checkpoint: dict[str, Any]
    expected_chunks: int
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.SNAPSHOT_BEGIN.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "snapshot_id": self.snapshot_id,
            "generation": self.generation,
            "catalog_rev": self.catalog_rev,
            "policy_rev": self.policy_rev,
            "scope": self.scope.to_dict(),
            "checkpoint": self.checkpoint,
            "expected_chunks": self.expected_chunks,
        }


@dataclass(frozen=True, slots=True)
class SnapshotChunk:
    session: str
    snapshot_id: str
    generation: str
    catalog_rev: int
    policy_rev: int
    index: int
    chunk_hash: str
    items: tuple[LiveSample, ...]
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.SNAPSHOT_CHUNK.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "snapshot_id": self.snapshot_id,
            "generation": self.generation,
            "catalog_rev": self.catalog_rev,
            "policy_rev": self.policy_rev,
            "index": self.index,
            "chunk_hash": self.chunk_hash,
            "items": [item.to_dict() for item in self.items],
        }


@dataclass(frozen=True, slots=True)
class SnapshotEnd:
    session: str
    snapshot_id: str
    generation: str
    catalog_rev: int
    policy_rev: int
    checkpoint: dict[str, Any]
    complete: bool
    manifest: SnapshotManifest
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.SNAPSHOT_END.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "snapshot_id": self.snapshot_id,
            "generation": self.generation,
            "catalog_rev": self.catalog_rev,
            "policy_rev": self.policy_rev,
            "checkpoint": self.checkpoint,
            "complete": self.complete,
            "manifest": self.manifest.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class Delta:
    session: str
    frame_seq: int
    catalog_rev: int
    policy_rev: int
    items: tuple[LiveSample, ...]
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.DELTA.value

    def to_dict(self) -> dict[str, Any]:
        return _data_frame_dict(self)


@dataclass(frozen=True, slots=True)
class Observed:
    session: str
    frame_seq: int
    catalog_rev: int
    policy_rev: int
    items: tuple[LiveSample, ...]
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.OBSERVED.value

    def to_dict(self) -> dict[str, Any]:
        return _data_frame_dict(self)


def _data_frame_dict(message: Delta | Observed) -> dict[str, Any]:
    return {
        "version": message.version,
        "type": message.type,
        "session": message.session,
        "frame_seq": message.frame_seq,
        "catalog_rev": message.catalog_rev,
        "policy_rev": message.policy_rev,
        "items": [item.to_dict() for item in message.items],
    }


@dataclass(frozen=True, slots=True)
class LiveAck:
    session: str
    frame_seq: int
    ack_kind: str
    credit_items: int
    credit_bytes: int
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.LIVE_ACK.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "frame_seq": self.frame_seq,
            "ack_kind": self.ack_kind,
            "credit_items": self.credit_items,
            "credit_bytes": self.credit_bytes,
        }


@dataclass(frozen=True, slots=True)
class SnapshotAck:
    """LIVE_ACK discriminated by snapshot_id+generation (no frame_seq); snapshot commits only."""

    session: str
    snapshot_id: str
    generation: str
    credit_items: int
    credit_bytes: int
    ack_kind: Literal["APPLIED"] = AckKind.APPLIED.value
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.LIVE_ACK.value

    def __post_init__(self) -> None:
        if self.ack_kind != AckKind.APPLIED.value:
            raise _fail(ErrorCode.INVALID_FIELD, "SnapshotAck ack_kind must be APPLIED.", "ack_kind")

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "snapshot_id": self.snapshot_id,
            "generation": self.generation,
            "ack_kind": self.ack_kind,
            "credit_items": self.credit_items,
            "credit_bytes": self.credit_bytes,
        }


@dataclass(frozen=True, slots=True)
class Credit:
    session: str
    credit_items: int
    credit_bytes: int
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.CREDIT.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "credit_items": self.credit_items,
            "credit_bytes": self.credit_bytes,
        }


@dataclass(frozen=True, slots=True)
class ResyncRequired:
    session: str
    reason: str
    scope: dict[str, Any]
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.RESYNC_REQUIRED.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "type": self.type,
            "session": self.session,
            "reason": self.reason,
            "scope": self.scope,
        }


@dataclass(frozen=True, slots=True)
class Ping:
    session: str | None = None
    nonce: str | None = None
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.PING.value

    def to_dict(self) -> dict[str, Any]:
        return _ping_pong_dict(self)


@dataclass(frozen=True, slots=True)
class Pong:
    session: str | None = None
    nonce: str | None = None
    version: int = PROTOCOL_VERSION
    type: str = LiveMessageType.PONG.value

    def to_dict(self) -> dict[str, Any]:
        return _ping_pong_dict(self)


def _ping_pong_dict(message: Ping | Pong) -> dict[str, Any]:
    payload: dict[str, Any] = {"version": message.version, "type": message.type}
    if message.session is not None:
        payload["session"] = message.session
    if message.nonce is not None:
        payload["nonce"] = message.nonce
    return payload


LiveMessage = (
    Hello
    | Accept
    | SnapshotBegin
    | SnapshotChunk
    | SnapshotEnd
    | Delta
    | Observed
    | LiveAck
    | SnapshotAck
    | Credit
    | ResyncRequired
    | Ping
    | Pong
)


def _canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def snapshot_chunk_hash(index: int, items: Sequence[LiveSample]) -> str:
    payload = {"index": index, "items": [item.to_dict() for item in items]}
    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def snapshot_content_hash(items: Sequence[LiveSample]) -> str:
    return hashlib.sha256(_canonical_bytes([item.to_dict() for item in items])).hexdigest()


def _validate_limits(limits: LiveProtocolLimits) -> LiveProtocolLimits:
    if not isinstance(limits, LiveProtocolLimits) or not isinstance(limits.session, LiveSessionLimits):
        raise _fail(ErrorCode.INVALID_LIMITS, "Protocol limits are invalid.")
    positive = (
        *(getattr(limits.session, name) for name in SESSION_LIMIT_FIELDS),
        limits.max_payload_depth,
        limits.max_json_depth,
        limits.max_json_keys,
        limits.max_json_list,
        limits.max_string_bytes,
        limits.max_id_bytes,
        limits.max_field_path_bytes,
        limits.max_event_uid_bytes,
        limits.max_capabilities,
        limits.max_capability_bytes,
        limits.max_scope_ids,
    )
    if any(type(value) is not int or value < 1 for value in positive):
        raise _fail(ErrorCode.INVALID_LIMITS, "Protocol limits must be positive integers.")
    return limits


def _check_session_limits_bounded(declared: LiveSessionLimits, local: LiveSessionLimits) -> None:
    if not isinstance(declared, LiveSessionLimits):
        raise _fail(ErrorCode.INVALID_FIELD, "Session limits must be an object.", "limits")
    for name in SESSION_LIMIT_FIELDS:
        value = getattr(declared, name)
        if type(value) is not int or value < 1:
            raise _fail(ErrorCode.INVALID_FIELD, "Session limit must be positive.", f"limits.{name}")
        if value > getattr(local, name):
            raise _fail(ErrorCode.LIMITS_EXCEEDED, "Session limit exceeds local maximum.", f"limits.{name}")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _fail(ErrorCode.DUPLICATE_JSON_KEY, "Duplicate JSON key is not allowed.")
        out[key] = value
    return out


def _reject_constant(_token: str) -> Any:
    raise _fail(ErrorCode.NON_FINITE_NUMBER, "Non-finite JSON number is not allowed.")


def _check_payload_depth(value: Any, max_depth: int) -> None:
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise _fail(ErrorCode.PAYLOAD_TOO_DEEP, "Payload nesting depth exceeds the limit.")
        if isinstance(node, dict):
            stack.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            stack.extend((child, depth + 1) for child in node)


def _parse_json_frame(raw: str | bytes | bytearray | memoryview, limits: LiveProtocolLimits) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            size = len(raw.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise _fail(ErrorCode.INVALID_UTF8, "Frame is not valid UTF-8.") from exc
        if size > limits.session.max_frame_bytes:
            raise _fail(ErrorCode.FRAME_TOO_LARGE, "Frame exceeds the maximum byte size.")
        text = raw
    elif isinstance(raw, (bytes, bytearray, memoryview)):
        data = bytes(raw)
        if len(data) > limits.session.max_frame_bytes:
            raise _fail(ErrorCode.FRAME_TOO_LARGE, "Frame exceeds the maximum byte size.")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _fail(ErrorCode.INVALID_UTF8, "Frame is not valid UTF-8.") from exc
    else:
        raise _fail(ErrorCode.INVALID_FRAME_TYPE, "Frame must be UTF-8 text or bytes.")
    if not text.strip():
        raise _fail(ErrorCode.INVALID_JSON, "Frame is empty.")
    try:
        parsed = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except LiveProtocolError:
        raise
    except RecursionError as exc:
        raise _fail(ErrorCode.PAYLOAD_TOO_DEEP, "Payload nesting depth exceeds the limit.") from exc
    except (TypeError, ValueError) as exc:
        raise _fail(ErrorCode.INVALID_JSON, "Frame is not valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise _fail(ErrorCode.INVALID_JSON, "Frame must be a JSON object.")
    _check_payload_depth(parsed, limits.max_payload_depth)
    return parsed


def _validate_json_value(value: Any, *, field_name: str, limits: LiveProtocolLimits) -> None:
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > limits.max_json_depth:
            raise _fail(ErrorCode.PAYLOAD_TOO_DEEP, "JSON value nesting depth exceeds limit.", field_name)
        if node is None or isinstance(node, bool):
            continue
        if type(node) is int:
            if node < MIN_INT64 or node > MAX_INT64:
                raise _fail(ErrorCode.VALUE_OUT_OF_RANGE, "Integer value is outside int64 range.", field_name)
            continue
        if type(node) is float:
            if not math.isfinite(node):
                raise _fail(ErrorCode.NON_FINITE_NUMBER, "Non-finite float is not allowed.", field_name)
            continue
        if isinstance(node, str):
            if len(node.encode("utf-8")) > limits.max_string_bytes:
                raise _fail(ErrorCode.STRING_TOO_LONG, "String exceeds maximum byte length.", field_name)
            continue
        if isinstance(node, list):
            if len(node) > limits.max_json_list:
                raise _fail(ErrorCode.PAYLOAD_TOO_WIDE, "JSON array exceeds maximum length.", field_name)
            stack.extend((child, depth + 1) for child in node)
            continue
        if isinstance(node, dict):
            if len(node) > limits.max_json_keys:
                raise _fail(ErrorCode.PAYLOAD_TOO_WIDE, "JSON object exceeds maximum width.", field_name)
            for key, child in node.items():
                if not isinstance(key, str):
                    raise _fail(ErrorCode.INVALID_FIELD, "JSON object keys must be strings.", field_name)
                if len(key.encode("utf-8")) > limits.max_string_bytes:
                    raise _fail(ErrorCode.STRING_TOO_LONG, "JSON key exceeds maximum byte length.", field_name)
                stack.append((child, depth + 1))
            continue
        raise _fail(ErrorCode.INVALID_FIELD, "Value is not JSON-serializable.", field_name)


def _parse_bounded_object(
    value: Any,
    *,
    field_name: str,
    limits: LiveProtocolLimits,
    require_non_empty: bool = True,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(ErrorCode.INVALID_FIELD, "Field must be a JSON object.", field_name)
    if require_non_empty and not value:
        raise _fail(ErrorCode.INVALID_FIELD, "Field must be a non-empty object.", field_name)
    _validate_json_value(value, field_name=field_name, limits=limits)
    return dict(value)


def _reject_unknown_fields(data: dict[str, Any], allowed: frozenset[str], *, field_name: str) -> None:
    unknown = [key for key in data if key not in allowed]
    if unknown:
        first = unknown[0]
        name = first[:64] if isinstance(first, str) else None
        field = field_name if name is None else f"{field_name}.{name}"
        raise _fail(ErrorCode.UNKNOWN_FIELD, "Unknown field is not allowed.", field)


def _require(data: dict[str, Any], key: str, *, field_name: str) -> Any:
    if key not in data:
        raise _fail(ErrorCode.MISSING_FIELD, "Missing required field.", field_name)
    return data[key]


def _parse_int(value: Any, *, field_name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        raise _fail(ErrorCode.INVALID_FIELD, "Field must be an integer.", field_name)
    if value < minimum or value > maximum:
        raise _fail(ErrorCode.VALUE_OUT_OF_RANGE, "Integer is outside allowed range.", field_name)
    return value


def _parse_int_field(data: dict[str, Any], key: str, *, field_name: str, minimum: int, maximum: int) -> int:
    value = _require(data, key, field_name=field_name)
    return _parse_int(value, field_name=field_name, minimum=minimum, maximum=maximum)


def _parse_token(value: Any, *, field_name: str, max_bytes: int, code: ErrorCode = ErrorCode.INVALID_ID) -> str:
    if not isinstance(value, str):
        raise _fail(ErrorCode.INVALID_FIELD, "Field must be a string.", field_name)
    if not value or len(value.encode("utf-8")) > max_bytes or not _TOKEN_RE.fullmatch(value):
        raise _fail(code, "Identifier or token is malformed or too long.", field_name)
    return value


def _parse_token_field(
    data: dict[str, Any],
    key: str,
    *,
    field_name: str,
    max_bytes: int,
    required: bool = True,
    code: ErrorCode = ErrorCode.INVALID_ID,
) -> str | None:
    if key not in data:
        if required:
            raise _fail(ErrorCode.MISSING_FIELD, "Missing required field.", field_name)
        return None
    return _parse_token(data[key], field_name=field_name, max_bytes=max_bytes, code=code)


_LIVE_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def contains_live_control(value: str) -> bool:
    """Live event identifiers and field paths exclude C0 and DEL, not all Unicode controls."""
    return _LIVE_CONTROL.search(value) is not None


def _parse_event_uid(value: Any, *, field_name: str, limits: LiveProtocolLimits) -> str:
    if not isinstance(value, str):
        raise _fail(ErrorCode.INVALID_FIELD, "event_uid must be a string.", field_name)
    if not value or len(value.encode("utf-8")) > limits.max_event_uid_bytes:
        raise _fail(ErrorCode.INVALID_ID, "event_uid is malformed or too long.", field_name)
    if contains_live_control(value):
        raise _fail(ErrorCode.INVALID_ID, "event_uid contains control characters.", field_name)
    return value


def _parse_capabilities(value: Any, *, field_name: str, limits: LiveProtocolLimits) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _fail(ErrorCode.INVALID_FIELD, "Capabilities must be a list.", field_name)
    if len(value) > limits.max_capabilities:
        raise _fail(ErrorCode.ITEMS_LIMIT_EXCEEDED, "Too many capabilities.", field_name)
    seen: set[str] = set()
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise _fail(ErrorCode.INVALID_FIELD, "Capability must be a string.", field_name)
        if not item or len(item.encode("utf-8")) > limits.max_capability_bytes or not _TOKEN_RE.fullmatch(item):
            raise _fail(ErrorCode.INVALID_FIELD, "Capability token is malformed.", field_name)
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _parse_timestamp(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, str) or len(value) > 64 or not _TS_RE.fullmatch(value):
        raise _fail(ErrorCode.INVALID_TIMESTAMP, "Timestamp must be ISO-8601 UTC/offset.", field_name)
    normalized = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise _fail(ErrorCode.INVALID_TIMESTAMP, "Timestamp is invalid.", field_name) from exc
    if parsed.tzinfo is None:
        raise _fail(ErrorCode.INVALID_TIMESTAMP, "Timestamp must include a timezone.", field_name)
    return parsed.astimezone(timezone.utc)


def _parse_sha256(value: Any, *, field_name: str, code: ErrorCode = ErrorCode.INVALID_FIELD) -> str:
    if not isinstance(value, str):
        raise _fail(ErrorCode.INVALID_FIELD, "Digest must be a string.", field_name)
    cleaned = value.strip().lower()
    if len(cleaned) != 64 or any(ch not in "0123456789abcdef" for ch in cleaned):
        raise _fail(code, "Digest must be 64 SHA-256 hex characters.", field_name)
    return cleaned


def _parse_sample(raw: Any, *, field_name: str, limits: LiveProtocolLimits) -> LiveSample:
    if not isinstance(raw, dict):
        raise _fail(ErrorCode.INVALID_FIELD, "Sample must be an object.", field_name)
    allowed = frozenset(
        {
            "source_kind", "source_id", "source_epoch", "sample_seq", "event_uid",
            "source_time", "received_time", "acquired_at", "value", "quality", "field_path",
        }
    )
    _reject_unknown_fields(raw, allowed, field_name=field_name)
    source_kind = _require(raw, "source_kind", field_name=f"{field_name}.source_kind")
    if not isinstance(source_kind, str) or source_kind not in LIVE_SOURCE_KINDS:
        raise _fail(ErrorCode.UNSUPPORTED_SOURCE_KIND, "Unsupported source_kind.", f"{field_name}.source_kind")
    source_id = _parse_token(
        _require(raw, "source_id", field_name=f"{field_name}.source_id"),
        field_name=f"{field_name}.source_id",
        max_bytes=limits.max_id_bytes,
    )
    field_path: str | None = None
    if raw.get("field_path") is not None:
        raw_path = raw["field_path"]
        if not isinstance(raw_path, str):
            raise _fail(ErrorCode.INVALID_FIELD, "field_path must be a string.", f"{field_name}.field_path")
        if (
            not raw_path
            or len(raw_path.encode("utf-8")) > limits.max_field_path_bytes
            or contains_live_control(raw_path)
        ):
            raise _fail(ErrorCode.INVALID_ID, "field_path is malformed or too long.", f"{field_name}.field_path")
        field_path = raw_path
    source_epoch = _parse_int_field(
        raw, "source_epoch", field_name=f"{field_name}.source_epoch", minimum=1, maximum=MAX_INT64
    )
    raw_seq = raw.get("sample_seq")
    sample_seq = (
        None
        if raw_seq is None
        else _parse_int(raw_seq, field_name=f"{field_name}.sample_seq", minimum=0, maximum=MAX_INT64)
    )
    event_uid = _parse_event_uid(
        _require(raw, "event_uid", field_name=f"{field_name}.event_uid"),
        field_name=f"{field_name}.event_uid",
        limits=limits,
    )
    received_time = _parse_timestamp(
        _require(raw, "received_time", field_name=f"{field_name}.received_time"),
        field_name=f"{field_name}.received_time",
    )
    acquired_at = _parse_timestamp(
        _require(raw, "acquired_at", field_name=f"{field_name}.acquired_at"),
        field_name=f"{field_name}.acquired_at",
    )
    raw_source_time = raw.get("source_time")
    source_time = (
        None
        if raw_source_time is None
        else _parse_timestamp(raw_source_time, field_name=f"{field_name}.source_time")
    )
    value = _require(raw, "value", field_name=f"{field_name}.value")
    _validate_json_value(value, field_name=f"{field_name}.value", limits=limits)
    quality = _require(raw, "quality", field_name=f"{field_name}.quality")
    if not isinstance(quality, str) or quality not in LIVE_QUALITIES:
        raise _fail(ErrorCode.INVALID_QUALITY, "Unsupported quality.", f"{field_name}.quality")
    return LiveSample(
        source_kind=source_kind,
        source_id=source_id,
        source_epoch=source_epoch,
        sample_seq=sample_seq,
        event_uid=event_uid,
        source_time=source_time,
        received_time=received_time,
        acquired_at=acquired_at,
        value=value,
        quality=quality,
        field_path=field_path,
    )


def _parse_scope(raw: Any, *, field_name: str, limits: LiveProtocolLimits) -> SnapshotScope:
    if not isinstance(raw, dict):
        raise _fail(ErrorCode.INVALID_FIELD, "scope must be an object.", field_name)
    _reject_unknown_fields(
        raw, frozenset({"tenant_id", "origin_installation_id", "source_kinds", "resource_ids"}), field_name=field_name
    )
    tenant_id = _parse_token(
        _require(raw, "tenant_id", field_name=f"{field_name}.tenant_id"),
        field_name=f"{field_name}.tenant_id",
        max_bytes=limits.max_id_bytes,
    )
    origin_id = _parse_token(
        _require(raw, "origin_installation_id", field_name=f"{field_name}.origin_installation_id"),
        field_name=f"{field_name}.origin_installation_id",
        max_bytes=limits.max_id_bytes,
    )
    raw_kinds = _require(raw, "source_kinds", field_name=f"{field_name}.source_kinds")
    if not isinstance(raw_kinds, list) or not raw_kinds:
        raise _fail(ErrorCode.INVALID_FIELD, "source_kinds must be a non-empty list.", f"{field_name}.source_kinds")
    kinds: list[str] = []
    for item in raw_kinds:
        if not isinstance(item, str) or item not in LIVE_SOURCE_KINDS:
            raise _fail(ErrorCode.UNSUPPORTED_SOURCE_KIND, "Unsupported source_kind.", f"{field_name}.source_kinds")
        if item not in kinds:
            kinds.append(item)
    resource_ids: list[str] = []
    if "resource_ids" in raw:
        raw_ids = raw["resource_ids"]
        if not isinstance(raw_ids, list):
            raise _fail(ErrorCode.INVALID_FIELD, "resource_ids must be a list.", f"{field_name}.resource_ids")
        if len(raw_ids) > limits.max_scope_ids:
            raise _fail(ErrorCode.ITEMS_LIMIT_EXCEEDED, "Too many resource_ids.", f"{field_name}.resource_ids")
        for item in raw_ids:
            token = _parse_token(item, field_name=f"{field_name}.resource_ids", max_bytes=limits.max_id_bytes)
            if token not in resource_ids:
                resource_ids.append(token)
    return SnapshotScope(
        tenant_id=tenant_id,
        origin_installation_id=origin_id,
        source_kinds=tuple(kinds),
        resource_ids=tuple(resource_ids),
    )


def _parse_manifest(raw: Any, *, field_name: str, limits: LiveProtocolLimits) -> SnapshotManifest:
    if not isinstance(raw, dict):
        raise _fail(ErrorCode.INVALID_FIELD, "manifest must be an object.", field_name)
    _reject_unknown_fields(
        raw, frozenset({"total_items", "chunk_count", "content_hash", "counts_by_kind"}), field_name=field_name
    )
    total_items = _parse_int_field(
        raw, "total_items", field_name=f"{field_name}.total_items", minimum=0,
        maximum=limits.session.max_snapshot_items,
    )
    chunk_count = _parse_int_field(
        raw, "chunk_count", field_name=f"{field_name}.chunk_count", minimum=0,
        maximum=limits.session.max_snapshot_chunks,
    )
    content_hash = _parse_sha256(
        _require(raw, "content_hash", field_name=f"{field_name}.content_hash"),
        field_name=f"{field_name}.content_hash",
        code=ErrorCode.MANIFEST_MISMATCH,
    )
    raw_counts = _require(raw, "counts_by_kind", field_name=f"{field_name}.counts_by_kind")
    if not isinstance(raw_counts, dict):
        raise _fail(ErrorCode.INVALID_FIELD, "counts_by_kind must be an object.", f"{field_name}.counts_by_kind")
    counts: dict[str, int] = {}
    for kind, value in raw_counts.items():
        if kind not in LIVE_SOURCE_KINDS:
            raise _fail(
                ErrorCode.UNSUPPORTED_SOURCE_KIND, "Unsupported source kind in counts_by_kind.",
                f"{field_name}.counts_by_kind",
            )
        counts[kind] = _parse_int(
            value, field_name=f"{field_name}.counts_by_kind.{kind}", minimum=0,
            maximum=limits.session.max_snapshot_items,
        )
    if sum(counts.values()) != total_items:
        raise _fail(ErrorCode.MANIFEST_MISMATCH, "Manifest counts do not sum to total_items.",
                    f"{field_name}.counts_by_kind")
    return SnapshotManifest(
        total_items=total_items,
        chunk_count=chunk_count,
        content_hash=content_hash,
        counts_by_kind=counts,
    )


def _parse_session_limits(raw: Any, *, field_name: str, limits: LiveProtocolLimits) -> LiveSessionLimits:
    if not isinstance(raw, dict):
        raise _fail(ErrorCode.INVALID_FIELD, "limits must be an object.", field_name)
    _reject_unknown_fields(raw, frozenset(SESSION_LIMIT_FIELDS), field_name=field_name)
    values: dict[str, int] = {}
    for name in SESSION_LIMIT_FIELDS:
        values[name] = _parse_int_field(raw, name, field_name=f"{field_name}.{name}", minimum=1, maximum=MAX_INT64)
    parsed = LiveSessionLimits(**values)
    _check_session_limits_bounded(parsed, limits.session)
    return parsed


def _parse_items(raw: Any, *, field_name: str, limits: LiveProtocolLimits) -> tuple[LiveSample, ...]:
    if not isinstance(raw, list):
        raise _fail(ErrorCode.INVALID_FIELD, "items must be a list.", field_name)
    if len(raw) > limits.session.max_items_per_frame:
        raise _fail(ErrorCode.ITEMS_LIMIT_EXCEEDED, "Too many items in frame.", field_name)
    return tuple(
        _parse_sample(item, field_name=f"{field_name}[{index}]", limits=limits)
        for index, item in enumerate(raw)
    )


def _session_and_meta(data: dict[str, Any], *, limits: LiveProtocolLimits) -> tuple[str, int, int]:
    session = _parse_token_field(data, "session", field_name="session", max_bytes=limits.max_id_bytes)
    assert session is not None
    catalog_rev = _parse_int_field(data, "catalog_rev", field_name="catalog_rev", minimum=0, maximum=MAX_INT64)
    policy_rev = _parse_int_field(data, "policy_rev", field_name="policy_rev", minimum=0, maximum=MAX_INT64)
    return session, catalog_rev, policy_rev


def _snapshot_identity(data: dict[str, Any], *, limits: LiveProtocolLimits) -> tuple[str, str]:
    snapshot_id = _parse_token_field(data, "snapshot_id", field_name="snapshot_id", max_bytes=limits.max_id_bytes)
    generation = _parse_token_field(data, "generation", field_name="generation", max_bytes=limits.max_id_bytes)
    assert snapshot_id is not None and generation is not None
    return snapshot_id, generation


def decode_live_message(
    raw: str | bytes | bytearray | memoryview,
    *,
    limits: LiveProtocolLimits | None = None,
) -> LiveMessage:
    """Decode and validate one bounded Live WSS frame; reject with a stable error code."""
    active_limits = _validate_limits(DEFAULT_LIMITS if limits is None else limits)
    data = _parse_json_frame(raw, active_limits)
    raw_version = _require(data, "version", field_name="version")
    if type(raw_version) is not int:
        raise _fail(ErrorCode.INVALID_FIELD, "version must be an integer.", "version")
    if raw_version != PROTOCOL_VERSION:
        raise _fail(ErrorCode.UNSUPPORTED_PROTOCOL_VERSION, "Unsupported protocol version.", "version")
    raw_type = _require(data, "type", field_name="type")
    if not isinstance(raw_type, str):
        raise _fail(ErrorCode.INVALID_FIELD, "type must be a string.", "type")
    if raw_type not in _MESSAGE_TYPES:
        raise _fail(ErrorCode.UNKNOWN_MESSAGE_TYPE, "Unknown message type.", "type")
    message_type = LiveMessageType(raw_type)

    if message_type is LiveMessageType.HELLO:
        allowed = frozenset({"version", "type", "catalog_rev", "policy_rev", "capabilities"})
        _reject_unknown_fields(data, allowed, field_name="HELLO")
        return Hello(
            catalog_rev=_parse_int_field(data, "catalog_rev", field_name="catalog_rev", minimum=0, maximum=MAX_INT64),
            policy_rev=_parse_int_field(data, "policy_rev", field_name="policy_rev", minimum=0, maximum=MAX_INT64),
            capabilities=_parse_capabilities(
                _require(data, "capabilities", field_name="capabilities"),
                field_name="capabilities",
                limits=active_limits,
            ),
        )

    if message_type is LiveMessageType.ACCEPT:
        allowed = frozenset({"version", "type", "session", "catalog_rev", "policy_rev", "capabilities", "limits"})
        _reject_unknown_fields(data, allowed, field_name="ACCEPT")
        session, catalog_rev, policy_rev = _session_and_meta(data, limits=active_limits)
        return Accept(
            session=session,
            catalog_rev=catalog_rev,
            policy_rev=policy_rev,
            capabilities=_parse_capabilities(
                _require(data, "capabilities", field_name="capabilities"),
                field_name="capabilities",
                limits=active_limits,
            ),
            limits=_parse_session_limits(
                _require(data, "limits", field_name="limits"),
                field_name="limits",
                limits=active_limits,
            ),
        )

    if message_type is LiveMessageType.SNAPSHOT_BEGIN:
        allowed = frozenset({
            "version", "type", "session", "snapshot_id", "generation", "catalog_rev",
            "policy_rev", "scope", "checkpoint", "expected_chunks",
        })
        _reject_unknown_fields(data, allowed, field_name="SNAPSHOT_BEGIN")
        session, catalog_rev, policy_rev = _session_and_meta(data, limits=active_limits)
        snapshot_id, generation = _snapshot_identity(data, limits=active_limits)
        return SnapshotBegin(
            session=session,
            snapshot_id=snapshot_id,
            generation=generation,
            catalog_rev=catalog_rev,
            policy_rev=policy_rev,
            scope=_parse_scope(_require(data, "scope", field_name="scope"), field_name="scope", limits=active_limits),
            checkpoint=_parse_bounded_object(
                _require(data, "checkpoint", field_name="checkpoint"),
                field_name="checkpoint",
                limits=active_limits,
            ),
            expected_chunks=_parse_int_field(
                data, "expected_chunks", field_name="expected_chunks", minimum=0,
                maximum=active_limits.session.max_snapshot_chunks,
            ),
        )

    if message_type is LiveMessageType.SNAPSHOT_CHUNK:
        allowed = frozenset({
            "version", "type", "session", "snapshot_id", "generation", "catalog_rev",
            "policy_rev", "index", "chunk_hash", "items",
        })
        _reject_unknown_fields(data, allowed, field_name="SNAPSHOT_CHUNK")
        session, catalog_rev, policy_rev = _session_and_meta(data, limits=active_limits)
        snapshot_id, generation = _snapshot_identity(data, limits=active_limits)
        index = _parse_int_field(
            data, "index", field_name="index", minimum=0, maximum=active_limits.session.max_snapshot_chunks - 1
        )
        chunk_hash = _parse_sha256(
            _require(data, "chunk_hash", field_name="chunk_hash"),
            field_name="chunk_hash",
            code=ErrorCode.CHUNK_HASH_MISMATCH,
        )
        items = _parse_items(_require(data, "items", field_name="items"), field_name="items", limits=active_limits)
        if not hmac.compare_digest(snapshot_chunk_hash(index, items), chunk_hash):
            raise _fail(ErrorCode.CHUNK_HASH_MISMATCH, "Snapshot chunk hash does not match items.", "chunk_hash")
        return SnapshotChunk(
            session=session,
            snapshot_id=snapshot_id,
            generation=generation,
            catalog_rev=catalog_rev,
            policy_rev=policy_rev,
            index=index,
            chunk_hash=chunk_hash,
            items=items,
        )

    if message_type is LiveMessageType.SNAPSHOT_END:
        allowed = frozenset({
            "version", "type", "session", "snapshot_id", "generation", "catalog_rev",
            "policy_rev", "checkpoint", "complete", "manifest",
        })
        _reject_unknown_fields(data, allowed, field_name="SNAPSHOT_END")
        session, catalog_rev, policy_rev = _session_and_meta(data, limits=active_limits)
        snapshot_id, generation = _snapshot_identity(data, limits=active_limits)
        complete = _require(data, "complete", field_name="complete")
        if type(complete) is not bool:
            raise _fail(ErrorCode.INVALID_FIELD, "complete must be a boolean.", "complete")
        return SnapshotEnd(
            session=session,
            snapshot_id=snapshot_id,
            generation=generation,
            catalog_rev=catalog_rev,
            policy_rev=policy_rev,
            checkpoint=_parse_bounded_object(
                _require(data, "checkpoint", field_name="checkpoint"),
                field_name="checkpoint",
                limits=active_limits,
            ),
            complete=complete,
            manifest=_parse_manifest(
                _require(data, "manifest", field_name="manifest"),
                field_name="manifest",
                limits=active_limits,
            ),
        )

    if message_type in (LiveMessageType.DELTA, LiveMessageType.OBSERVED):
        allowed = frozenset({"version", "type", "session", "frame_seq", "catalog_rev", "policy_rev", "items"})
        _reject_unknown_fields(data, allowed, field_name=message_type.value)
        session, catalog_rev, policy_rev = _session_and_meta(data, limits=active_limits)
        frame_seq = _parse_int_field(data, "frame_seq", field_name="frame_seq", minimum=1, maximum=MAX_INT64)
        items = _parse_items(_require(data, "items", field_name="items"), field_name="items", limits=active_limits)
        cls = Delta if message_type is LiveMessageType.DELTA else Observed
        return cls(session=session, frame_seq=frame_seq, catalog_rev=catalog_rev, policy_rev=policy_rev, items=items)

    if message_type is LiveMessageType.LIVE_ACK:
        has_snapshot_fields = "snapshot_id" in data or "generation" in data
        if has_snapshot_fields and "frame_seq" in data:
            raise _fail(ErrorCode.INVALID_FIELD, "LIVE_ACK cannot mix frame_seq and snapshot fields.", "frame_seq")
        if has_snapshot_fields:
            allowed = frozenset({
                "version", "type", "session", "snapshot_id", "generation",
                "ack_kind", "credit_items", "credit_bytes",
            })
            _reject_unknown_fields(data, allowed, field_name="LIVE_ACK")
            session = _parse_token_field(data, "session", field_name="session", max_bytes=active_limits.max_id_bytes)
            snapshot_id = _parse_token_field(
                data, "snapshot_id", field_name="snapshot_id", max_bytes=active_limits.max_id_bytes
            )
            generation = _parse_token_field(
                data, "generation", field_name="generation", max_bytes=active_limits.max_id_bytes
            )
            assert session is not None and snapshot_id is not None and generation is not None
            ack_kind = _require(data, "ack_kind", field_name="ack_kind")
            if ack_kind != AckKind.APPLIED.value:
                raise _fail(ErrorCode.INVALID_FIELD, "Snapshot LIVE_ACK requires ack_kind APPLIED.", "ack_kind")
            return SnapshotAck(
                session=session,
                snapshot_id=snapshot_id,
                generation=generation,
                ack_kind=ack_kind,
                credit_items=_parse_int_field(
                    data, "credit_items", field_name="credit_items", minimum=0,
                    maximum=active_limits.session.max_credit_items,
                ),
                credit_bytes=_parse_int_field(
                    data, "credit_bytes", field_name="credit_bytes", minimum=0,
                    maximum=active_limits.session.max_credit_bytes,
                ),
            )
        allowed = frozenset({"version", "type", "session", "frame_seq", "ack_kind", "credit_items", "credit_bytes"})
        _reject_unknown_fields(data, allowed, field_name="LIVE_ACK")
        session = _parse_token_field(data, "session", field_name="session", max_bytes=active_limits.max_id_bytes)
        assert session is not None
        ack_kind = _require(data, "ack_kind", field_name="ack_kind")
        if not isinstance(ack_kind, str) or ack_kind not in _ACK_KINDS:
            raise _fail(ErrorCode.INVALID_FIELD, "Unsupported ack_kind.", "ack_kind")
        return LiveAck(
            session=session,
            frame_seq=_parse_int_field(data, "frame_seq", field_name="frame_seq", minimum=1, maximum=MAX_INT64),
            ack_kind=ack_kind,
            credit_items=_parse_int_field(
                data, "credit_items", field_name="credit_items", minimum=0,
                maximum=active_limits.session.max_credit_items,
            ),
            credit_bytes=_parse_int_field(
                data, "credit_bytes", field_name="credit_bytes", minimum=0,
                maximum=active_limits.session.max_credit_bytes,
            ),
        )

    if message_type is LiveMessageType.CREDIT:
        allowed = frozenset({"version", "type", "session", "credit_items", "credit_bytes"})
        _reject_unknown_fields(data, allowed, field_name="CREDIT")
        session = _parse_token_field(data, "session", field_name="session", max_bytes=active_limits.max_id_bytes)
        assert session is not None
        return Credit(
            session=session,
            credit_items=_parse_int_field(
                data, "credit_items", field_name="credit_items", minimum=0,
                maximum=active_limits.session.max_credit_items,
            ),
            credit_bytes=_parse_int_field(
                data, "credit_bytes", field_name="credit_bytes", minimum=0,
                maximum=active_limits.session.max_credit_bytes,
            ),
        )

    if message_type is LiveMessageType.RESYNC_REQUIRED:
        allowed = frozenset({"version", "type", "session", "reason", "scope"})
        _reject_unknown_fields(data, allowed, field_name="RESYNC_REQUIRED")
        session = _parse_token_field(data, "session", field_name="session", max_bytes=active_limits.max_id_bytes)
        assert session is not None
        return ResyncRequired(
            session=session,
            reason=_parse_token(
                _require(data, "reason", field_name="reason"),
                field_name="reason",
                max_bytes=active_limits.max_capability_bytes,
                code=ErrorCode.INVALID_FIELD,
            ),
            scope=_parse_bounded_object(
                _require(data, "scope", field_name="scope"),
                field_name="scope",
                limits=active_limits,
            ),
        )

    # PING / PONG: liveness only; no signal timestamp/value fields accepted.
    allowed = frozenset({"version", "type", "session", "nonce"})
    _reject_unknown_fields(data, allowed, field_name=message_type.value)
    session = _parse_token_field(
        data, "session", field_name="session", max_bytes=active_limits.max_id_bytes, required=False
    )
    nonce = _parse_token_field(
        data, "nonce", field_name="nonce", max_bytes=active_limits.max_capability_bytes,
        required=False, code=ErrorCode.INVALID_FIELD,
    )
    if message_type is LiveMessageType.PING:
        return Ping(session=session, nonce=nonce)
    return Pong(session=session, nonce=nonce)


def encode_live_message(message: LiveMessage, *, limits: LiveProtocolLimits | None = None) -> bytes:
    """Serialize one message to canonical UTF-8 JSON and enforce the frame byte bound."""
    active_limits = _validate_limits(DEFAULT_LIMITS if limits is None else limits)
    if not isinstance(message, (Hello, Accept, SnapshotBegin, SnapshotChunk, SnapshotEnd, Delta,
                                Observed, LiveAck, SnapshotAck, Credit, ResyncRequired, Ping, Pong)):
        raise _fail(ErrorCode.INVALID_FRAME_TYPE, "Unsupported protocol message type.")
    try:
        encoded = _canonical_bytes(message.to_dict())
    except (TypeError, ValueError) as exc:
        raise _fail(ErrorCode.INVALID_FIELD, "Message is not JSON-serializable.") from exc
    if len(encoded) > active_limits.session.max_frame_bytes:
        raise _fail(ErrorCode.FRAME_TOO_LARGE, "Encoded frame exceeds the maximum byte size.")
    return encoded
