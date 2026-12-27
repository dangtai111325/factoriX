"""Bounded Edge Live WSS sender (P0.2 §8 / master IV.1).

This module adapts the shared bounded wire codec and the existing TLS-pinned
``live_transport.connect_live_peer`` into a single bounded Edge sender loop:

* bounded dirty/latest coalescing keyed by ``(source_kind, source_id, field_path)`` with
  authoritative ordering evidence ``(epoch, received_time, seq, event_uid)``;
* consistent PostgreSQL committed snapshot enumeration (read-only REPEATABLE READ) with real
  ``received_time`` vs ``acquired_at`` timestamps, sequence and ``event_uid`` fallback;
* one bounded session loop with negotiated limits/credits, ACK checks, snapshot handshake and
  current export-scope/policy revalidation;
* snapshot acknowledgement via the shared codec ``SnapshotAck`` frame (``LIVE_ACK`` with
  ``session + snapshot_id + generation + ack_kind=APPLIED + credits`` and no ``frame_seq``).

No database writes, legacy-outbox cutover or state transitions happen here.  Enumeration and
persistence are injected callbacks; the default read-only helpers only SELECT and open a
read-only snapshot transaction.  Callers may wire persistence callbacks once a cutover is
explicitly approved.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from itertools import islice
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from factorix.application import live_trace
from factorix.application.replication.catalog_export import canonical_hash
from factorix.application.replication.live_transport import connect_live_peer
from factorix.application.replication.policy import (
    filter_model_body,
    is_record_authorized,
    load_resource_ancestors,
)
from factorix.modules.common import as_uuid, fetch_all, fetch_one
from factorix.platform.security import decrypt_secret
from factorix.platform.settings import get_settings
from factorix_core.contracts.replication_live import (
    DEFAULT_LIMITS,
    Accept,
    AckKind,
    Credit,
    Delta,
    ErrorCode,
    Hello,
    LiveAck,
    LiveProtocolError,
    LiveProtocolLimits,
    LiveSample,
    LiveSessionLimits,
    Observed,
    Ping,
    Pong,
    ResyncRequired,
    SnapshotAck,
    SnapshotBegin,
    SnapshotChunk,
    SnapshotEnd,
    SnapshotManifest,
    SnapshotScope,
    contains_live_control,
    decode_live_message,
    encode_live_message,
    sample_ordering_key,
    snapshot_chunk_hash,
    snapshot_content_hash,
)

logger = logging.getLogger(__name__)

DEFAULT_CAPABILITIES = ("live-v1",)
REQUIRED_CAPABILITIES = frozenset({"live-v1"})
LIVE_SOURCE_KINDS = ("signal", "model")
WIRE_QUALITIES = frozenset({"GOOD", "UNCERTAIN", "BAD"})
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_DEFAULT_MAX_ID_BYTES = 128
_DEFAULT_MAX_EVENT_UID_BYTES = 256
_DEFAULT_MAX_FIELD_PATH_BYTES = 256
_CHECKPOINT_SCHEMA = "factorix.live.snapshot.checkpoint.v1"
_CHECKPOINT_COVERAGE = "FULL_AUTHORIZED_SCOPE"
_CHECKPOINT_ID_DIGEST_SEMANTICS = "sha256(canonical_json(sorted(ids)))"
_CHECKPOINT_MAX_IDS_PER_LIST = 512
_CHECKPOINT_MAX_SCOPE_IDS = 128

OrderingVersion = tuple[int, datetime, int, str]


class LiveSenderError(RuntimeError):
    """Secret-free sender failure with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class LiveVersionConflict(LiveSenderError):
    """Same source and ordering version carried conflicting content."""


class LiveSenderResync(LiveSenderError):
    """The current session cannot continue safely; reconnect and resnapshot."""


class SnapshotTooLarge(LiveSenderError):
    """Committed snapshot cannot fit the negotiated snapshot bounds."""


@dataclass(frozen=True, slots=True)
class DirtyKey:
    source_kind: str
    source_id: str
    field_path: str | None = None

    @classmethod
    def from_sample(cls, sample: LiveSample) -> DirtyKey:
        return cls(sample.source_kind, sample.source_id, sample.field_path)


@dataclass(slots=True)
class DirtyEntry:
    key: DirtyKey
    sample: LiveSample
    version: OrderingVersion
    resource_id: str | None
    generation: str | None
    sequence: int
    last_sent_seq: int = 0


class BoundedDirtyBuffer:
    """Bounded latest-per-key coalescing buffer; older versions never overwrite newer ones."""

    def __init__(self, max_keys: int = 5000) -> None:
        if int(max_keys) < 1:
            raise ValueError("max_keys must be positive")
        self.max_keys = int(max_keys)
        self._entries: dict[DirtyKey, DirtyEntry] = {}
        self._sequence = 0
        self._send_sequence = 0
        self.overflow = False
        self.coalesced = 0
        self.old_ignored = 0
        self._trace_replace: Callable[[DirtyEntry, LiveSample], None] | None = None

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def sequence(self) -> int:
        return self._sequence

    def keys(self) -> list[DirtyKey]:
        return list(self._entries)

    def mark(
        self,
        sample: LiveSample,
        *,
        resource_id: str | None = None,
        generation: str | None = None,
    ) -> bool:
        _validate_sample_times(sample)
        key = DirtyKey.from_sample(sample)
        version = sample_ordering_key(sample)
        existing = self._entries.get(key)
        if existing is not None:
            if version == existing.version:
                if existing.sample == sample:
                    self.coalesced += 1
                    return False
                raise LiveVersionConflict(
                    "CONFLICTING_LIVE_VERSION",
                    "The same source and ordering version arrived with conflicting content.",
                )
            if version < existing.version:
                self.old_ignored += 1
                return False
            if self._trace_replace is not None:
                self._trace_replace(existing, sample)
            self._entries[key] = DirtyEntry(
                key=key,
                sample=sample,
                version=version,
                resource_id=resource_id or existing.resource_id,
                generation=generation or existing.generation,
                sequence=existing.sequence,
                last_sent_seq=existing.last_sent_seq,
            )
            self.coalesced += 1
            return True
        if len(self._entries) >= self.max_keys:
            self.overflow = True
            return False
        self._sequence += 1
        self._entries[key] = DirtyEntry(
            key=key,
            sample=sample,
            version=version,
            resource_id=resource_id,
            generation=generation,
            sequence=self._sequence,
        )
        return True

    def prune(self, allowed: Callable[[DirtyEntry], bool]) -> int:
        removed = [key for key, entry in self._entries.items() if not allowed(entry)]
        for key in removed:
            self._entries.pop(key, None)
        return len(removed)

    def drop_covered(self, samples: Sequence[LiveSample]) -> int:
        removed = 0
        for sample in samples:
            key = DirtyKey.from_sample(sample)
            entry = self._entries.get(key)
            if entry is not None and entry.version <= sample_ordering_key(sample):
                self._entries.pop(key, None)
                removed += 1
        return removed

    def ack_applied(self, sent_versions: Mapping[DirtyKey, OrderingVersion]) -> int:
        removed = 0
        for key, version in sent_versions.items():
            entry = self._entries.get(key)
            if entry is not None and entry.version <= version:
                self._entries.pop(key, None)
                removed += 1
        return removed

    def drop_exact(self, key: DirtyKey, version: OrderingVersion) -> bool:
        entry = self._entries.get(key)
        if entry is not None and entry.version == version:
            self._entries.pop(key, None)
            return True
        return False

    def entries(self) -> list[DirtyEntry]:
        return sorted(
            self._entries.values(),
            key=lambda entry: (entry.last_sent_seq, entry.sequence, entry.key),
        )

    def mark_sent(self, keys: Sequence[DirtyKey]) -> None:
        self._send_sequence += 1
        for key in keys:
            entry = self._entries.get(key)
            if entry is not None:
                entry.last_sent_seq = self._send_sequence

    def clear_overflow(self) -> None:
        self.overflow = False


@dataclass(frozen=True, slots=True)
class EdgeLiveContext:
    """Read-only snapshot of current peer/scope/policy state for one Edge sender session."""

    peer_trust_id: str
    tenant_id: str
    origin_installation_id: str
    endpoint: str
    tls_fingerprint: str
    token: str = field(repr=False)
    export_scope: Mapping[str, Any] = field(default_factory=lambda: {"mode": "ALL"})
    policy: Mapping[str, Any] | None = None
    ancestors: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    signal_resources: Mapping[str, str] = field(default_factory=dict)
    model_resources: Mapping[str, str] = field(default_factory=dict)
    catalog_rev: int = 0
    policy_rev: int = 1
    active_epoch: int = 1
    generation: str = "generation-1"
    scope_resource_ids: tuple[str, ...] = ()
    paused: bool = False
    key_version: int = 1


@dataclass
class LiveSenderCallbacks:
    """Injected enumeration and persistence callbacks; defaults never write to the database."""

    load_context: Callable[[], Awaitable[EdgeLiveContext | None]]
    read_snapshot: Callable[[EdgeLiveContext, LiveSessionLimits], Awaitable[Sequence[LiveSample]]] | None = None
    session_factory: Callable[[], Any] | None = None
    load_latest: Callable[[EdgeLiveContext, Sequence[DirtyKey]], Awaitable[Sequence[LiveSample]]] | None = None
    enumerate_latest: Callable[[EdgeLiveContext], Awaitable[Sequence[LiveSample]]] | None = None
    on_snapshot_applied: Callable[[EdgeLiveContext, SnapshotAck], Awaitable[None]] | None = None
    on_frame_applied: Callable[[EdgeLiveContext, LiveAck, tuple[LiveSample, ...]], Awaitable[None]] | None = None
    on_frame_rejected: Callable[[EdgeLiveContext, LiveAck], Awaitable[None]] | None = None


@dataclass(frozen=True, slots=True)
class LiveSenderConfig:
    flush_interval_ms: int = 250
    scope_revalidate_s: float = 1.0
    reconcile_interval_s: float = 5.0
    handshake_timeout_s: float = 5.0
    send_timeout_s: float = 5.0
    snapshot_ack_timeout_s: float = 15.0
    ack_timeout_s: float = 10.0
    heartbeat_interval_s: float = 15.0
    heartbeat_timeout_s: float = 10.0
    idle_wait_s: float = 1.0
    min_backoff_s: float = 1.0
    max_backoff_s: float = 30.0
    max_dirty_keys: int = 5000
    capabilities: tuple[str, ...] = DEFAULT_CAPABILITIES


@dataclass
class LiveSenderStats:
    reconnects: int = 0
    successful_handshakes: int = 0
    snapshots_sent: int = 0
    snapshots_applied: int = 0
    frames_sent: int = 0
    frames_applied: int = 0
    frames_duplicate: int = 0
    frames_staged: int = 0
    frames_rejected: int = 0
    items_sent: int = 0
    items_coalesced: int = 0
    items_pruned: int = 0
    invalid_items_skipped: int = 0
    oversized_items_skipped: int = 0
    resyncs: int = 0
    paused_skips: int = 0
    last_error: str | None = None


@dataclass(slots=True)
class _InFlightFrame:
    frame_seq: int
    items: tuple[LiveSample, ...]
    versions: dict[DirtyKey, OrderingVersion]
    sent_at: float


# ---------------------------------------------------------------------------
# Pure row mapping and policy filtering
# ---------------------------------------------------------------------------


def _as_utc(value: Any, *, field_name: str) -> datetime:
    if isinstance(value, str):
        normalized = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise LiveSenderError("INVALID_TIMESTAMP", f"{field_name} is not a valid timestamp.") from exc
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise LiveSenderError("INVALID_TIMESTAMP", f"{field_name} is missing or invalid.")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _optional_utc(value: Any, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    return _as_utc(value, field_name=field_name)


def _validate_sample_times(sample: LiveSample) -> None:
    if not isinstance(sample, LiveSample):
        raise LiveSenderError("INVALID_SAMPLE", "Live item must be a LiveSample.")
    for name in ("received_time", "acquired_at"):
        value = getattr(sample, name)
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise LiveSenderError("INVALID_TIMESTAMP", f"{name} must be timezone-aware.")
    if sample.source_time is not None and (
        not isinstance(sample.source_time, datetime) or sample.source_time.tzinfo is None
    ):
        raise LiveSenderError("INVALID_TIMESTAMP", "source_time must be timezone-aware.")
    if sample.source_epoch < 1:
        raise LiveSenderError("INVALID_EPOCH", "source_epoch must be positive.")
    if sample.sample_seq is not None and sample.sample_seq < 0:
        raise LiveSenderError("INVALID_SEQUENCE", "sample_seq cannot be negative.")
    if not sample.event_uid or len(sample.event_uid.encode("utf-8")) > _DEFAULT_MAX_EVENT_UID_BYTES:
        raise LiveSenderError("INVALID_EVENT_UID", "event_uid must be non-empty and bounded.")
    if contains_live_control(sample.event_uid):
        raise LiveSenderError("INVALID_EVENT_UID", "event_uid contains control characters.")
    if (
        not sample.source_id
        or len(sample.source_id.encode("utf-8")) > _DEFAULT_MAX_ID_BYTES
        or not _TOKEN_RE.fullmatch(sample.source_id)
    ):
        raise LiveSenderError("INVALID_SOURCE_ID", "source_id is malformed or too long.")
    if sample.field_path is not None and (
        not sample.field_path
        or len(sample.field_path.encode("utf-8")) > _DEFAULT_MAX_FIELD_PATH_BYTES
        or contains_live_control(sample.field_path)
    ):
        raise LiveSenderError("INVALID_FIELD_PATH", "field_path is malformed or too long.")
    if sample.quality not in WIRE_QUALITIES:
        raise LiveSenderError("INVALID_QUALITY", "quality must be GOOD, UNCERTAIN or BAD.")


def _unwrap_value(raw: Any) -> Any:
    value = raw
    if isinstance(value, (bytes, bytearray, memoryview)):
        value = bytes(value).decode("utf-8")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    if isinstance(value, dict) and "v" in value:
        return value["v"]
    return value


def _wire_quality(raw: Any) -> str:
    quality = str(raw or "").strip().upper()
    if quality in WIRE_QUALITIES:
        return quality
    # Never invent GOOD for missing/legacy quality values.
    return "UNCERTAIN"


def signal_row_to_live_sample(row: Mapping[str, Any]) -> LiveSample:
    """Map one committed ``latest_signal_state`` row without fabricating timestamps."""
    signal_id = str(row["signal_id"])
    epoch = max(1, int(row.get("data_epoch") or 1))
    received = _as_utc(row.get("received_time"), field_name="received_time")
    acquired = _optional_utc(row.get("last_acquired_at"), field_name="last_acquired_at") or received
    source_time = _optional_utc(row.get("source_time"), field_name="source_time")
    event_uid = row.get("event_uid")
    if event_uid is None or str(event_uid) == "":
        event_uid = row.get("observation_id")
    event_uid = "" if event_uid is None else str(event_uid)
    if not event_uid:
        raise LiveSenderError(
            "MISSING_EVENT_UID",
            "Committed signal row has no authoritative event_uid or observation_id.",
        )
    raw_seq = row.get("source_sequence")
    sample_seq = None if raw_seq is None else int(raw_seq)
    return LiveSample(
        source_kind="signal",
        source_id=signal_id,
        source_epoch=epoch,
        sample_seq=sample_seq,
        event_uid=event_uid,
        source_time=source_time,
        received_time=received,
        acquired_at=acquired,
        value=_unwrap_value(row.get("value_json")),
        quality=_wire_quality(row.get("quality")),
        field_path=None,
    )


def _model_event_uid(group_id: str, epoch: int, sampled_at: datetime) -> str:
    """Match capture.capture_model_samples_safely's committed model event key exactly."""
    return hashlib.sha256(f"model:{group_id}:{epoch}:{sampled_at.isoformat()}".encode("utf-8")).hexdigest()


def model_row_to_live_sample(
    row: Mapping[str, Any],
    *,
    context: EdgeLiveContext,
    active_epoch: int,
) -> LiveSample | None:
    """Map one committed ``model_state`` row, applying current export scope and field policy.

    The deterministic model event key uses the committed group ID, committed active epoch and
    committed ``model_state.sampled_at`` exactly as ``capture_model_samples_safely`` derived it;
    missing timestamps fail closed and never fall back to wall-clock ``now``.
    """
    group_id = str(row["group_id"])
    resource_id = str(row.get("resource_id") or "")
    if not resource_id:
        return None
    ancestors = list(context.ancestors.get(resource_id, ()))
    export_scope = dict(context.export_scope)
    policy = dict(context.policy) if context.policy is not None else None
    if not is_record_authorized(
        stream_kind="latest_model",
        export_scope=export_scope,
        policy=policy,
        resource_id=resource_id,
        ancestor_resource_ids=ancestors,
        source_kind="model",
        source_id=group_id,
        field_path=None,
    ):
        return None
    sanitized, excluded = filter_model_body(
        row.get("body_text"),
        model_id=group_id,
        resource_id=resource_id,
        ancestors=ancestors,
        export_scope=export_scope,
        policy=policy,
    )
    if not isinstance(sanitized, dict):
        return None
    if not sanitized and excluded:
        return None
    value: Any = sanitized
    sampled_at = _as_utc(row.get("sampled_at"), field_name="sampled_at")
    updated_at = _optional_utc(row.get("updated_at"), field_name="updated_at") or sampled_at
    epoch = max(1, int(active_epoch or 1))
    quality = "GOOD" if int(row.get("error_count") or 0) == 0 else "UNCERTAIN"
    return LiveSample(
        source_kind="model",
        source_id=group_id,
        source_epoch=epoch,
        sample_seq=None,
        event_uid=_model_event_uid(group_id, epoch, sampled_at),
        source_time=sampled_at,
        received_time=updated_at,
        acquired_at=sampled_at,
        value=value,
        quality=quality,
        field_path=None,
    )


def authorize_sample(
    sample: LiveSample,
    context: EdgeLiveContext,
    *,
    resource_id: str | None = None,
) -> LiveSample | None:
    """Recheck current export scope/policy/epoch and sanitize model bodies; fail closed."""
    if sample.field_path is not None:
        return None
    if resource_id is None:
        if sample.source_kind == "signal":
            resource_id = context.signal_resources.get(sample.source_id)
        elif sample.source_kind == "model":
            resource_id = context.model_resources.get(sample.source_id)
    if not resource_id:
        return None
    ancestors = list(context.ancestors.get(resource_id, ()))
    stream_kind = "latest_signal" if sample.source_kind == "signal" else "latest_model"
    export_scope = dict(context.export_scope)
    policy = dict(context.policy) if context.policy is not None else None
    if sample.source_epoch != int(context.active_epoch):
        return None
    if not is_record_authorized(
        stream_kind=stream_kind,
        export_scope=export_scope,
        policy=policy,
        resource_id=resource_id,
        ancestor_resource_ids=ancestors,
        source_kind=sample.source_kind,
        source_id=sample.source_id,
        field_path=sample.field_path,
    ):
        return None
    if sample.source_kind == "model" and sample.field_path is None:
        sanitized, excluded = filter_model_body(
            sample.value,
            model_id=sample.source_id,
            resource_id=resource_id,
            ancestors=ancestors,
            export_scope=export_scope,
            policy=policy,
        )
        if not isinstance(sanitized, dict):
            return None
        if not sanitized and excluded:
            return None
        if sanitized != sample.value:
            sample = replace(sample, value=sanitized)
    return sample


def authorized_source_ids(context: EdgeLiveContext) -> dict[str, tuple[str, ...]]:
    """Return sorted authorized source IDs per kind from the current context catalog."""
    export_scope = dict(context.export_scope)
    policy = dict(context.policy) if context.policy is not None else None
    authorized: dict[str, list[str]] = {kind: [] for kind in LIVE_SOURCE_KINDS}
    for kind, resources in (("signal", context.signal_resources), ("model", context.model_resources)):
        for source_id, resource_id in resources.items():
            if not resource_id:
                continue
            ancestors = list(context.ancestors.get(str(resource_id), ()))
            if is_record_authorized(
                stream_kind=f"latest_{kind}",
                export_scope=export_scope,
                policy=policy,
                resource_id=str(resource_id),
                ancestor_resource_ids=ancestors,
                source_kind=kind,
                source_id=str(source_id),
                field_path=None,
            ):
                authorized[kind].append(str(source_id))
    return {kind: tuple(sorted(values)) for kind, values in authorized.items()}


def _canonical_id_digest(ids: Sequence[str]) -> str:
    return canonical_hash(list(ids))


def build_snapshot_checkpoint(
    *,
    context: EdgeLiveContext,
    samples: Sequence[LiveSample],
    catalog_rev: int,
    policy_rev: int,
    dirty_seq: int,
) -> dict[str, Any]:
    """Build bounded snapshot metadata distinguishing full scope, partial lists and no-data.

    Authorized source IDs lacking a committed/sendable snapshot value are listed only in
    checkpoint metadata; no synthetic ``LiveSample`` is ever created.

    Each ``source_id_metadata[*][*].sha256`` is
    ``factorix.application.replication.catalog_export.canonical_hash(sorted(full_ids))``:
    SHA-256 over canonical JSON (``sort_keys=True, separators=(",", ":"), default=str``) of
    the full ascending ID list before any truncation.  The receiver derives expected authorized
    IDs itself and verifies counts, digests and the disjoint present/missing union; it must not
    trust ``coverage`` or truncated lists alone.
    """
    authorized = authorized_source_ids(context)
    present_sets: dict[str, set[str]] = {kind: set() for kind in LIVE_SOURCE_KINDS}
    for sample in samples:
        if sample.source_kind in present_sets and sample.field_path is None:
            present_sets[sample.source_kind].add(sample.source_id)
    present = {kind: tuple(sorted(present_sets[kind])) for kind in LIVE_SOURCE_KINDS}
    missing = {
        kind: tuple(sorted(set(authorized[kind]) - present_sets[kind])) for kind in LIVE_SOURCE_KINDS
    }
    metadata: dict[str, dict[str, dict[str, Any]]] = {}
    for category, mapping in (("present", present), ("missing", missing)):
        metadata[category] = {}
        for kind in LIVE_SOURCE_KINDS:
            ids = mapping[kind]
            metadata[category][kind] = {
                "count": len(ids),
                "sha256": _canonical_id_digest(ids),
                "truncated": len(ids) > _CHECKPOINT_MAX_IDS_PER_LIST,
            }
    scope_ids = tuple(sorted(str(item) for item in context.scope_resource_ids))
    return {
        "schema": _CHECKPOINT_SCHEMA,
        "catalog_rev": int(catalog_rev),
        "policy_rev": int(policy_rev),
        "active_epoch": int(context.active_epoch),
        "dirty_seq": int(dirty_seq),
        "coverage": _CHECKPOINT_COVERAGE,
        "id_digest_semantics": _CHECKPOINT_ID_DIGEST_SEMANTICS,
        "scope": {
            "mode": str(context.export_scope.get("mode") or "ALL").upper(),
            "source_kinds": list(LIVE_SOURCE_KINDS),
            "resource_ids": list(scope_ids[:_CHECKPOINT_MAX_SCOPE_IDS]),
            "resource_ids_count": len(scope_ids),
            "resource_ids_sha256": _canonical_id_digest(scope_ids),
            "resource_ids_truncated": len(scope_ids) > _CHECKPOINT_MAX_SCOPE_IDS,
        },
        "present_source_ids": {
            kind: list(present[kind][:_CHECKPOINT_MAX_IDS_PER_LIST]) for kind in LIVE_SOURCE_KINDS
        },
        "missing_source_ids": {
            kind: list(missing[kind][:_CHECKPOINT_MAX_IDS_PER_LIST]) for kind in LIVE_SOURCE_KINDS
        },
        "source_id_metadata": metadata,
    }


def _entry_resource_id(entry: DirtyEntry, context: EdgeLiveContext) -> str | None:
    if entry.resource_id:
        return entry.resource_id
    if entry.key.source_kind == "signal":
        return context.signal_resources.get(entry.key.source_id)
    if entry.key.source_kind == "model":
        return context.model_resources.get(entry.key.source_id)
    return None


def _prune_dirty_for_context(
    dirty: BoundedDirtyBuffer,
    context: EdgeLiveContext,
    stats: LiveSenderStats,
) -> int:
    def allowed(entry: DirtyEntry) -> bool:
        if entry.generation is not None and entry.generation != context.generation:
            return False
        if entry.sample.source_epoch != context.active_epoch:
            return False
        resource_id = _entry_resource_id(entry, context)
        return authorize_sample(entry.sample, context, resource_id=resource_id) is not None

    removed = dirty.prune(allowed)
    stats.items_pruned += removed
    return removed


def _scope_for(context: EdgeLiveContext, limits: LiveSessionLimits) -> SnapshotScope:
    _ = limits
    resource_ids = tuple(sorted(str(item) for item in context.scope_resource_ids))
    if len(resource_ids) > DEFAULT_LIMITS.max_scope_ids:
        raise LiveSenderError("SCOPE_TOO_LARGE", "Snapshot scope resource_ids exceeds protocol bounds.")
    for item in (context.tenant_id, context.origin_installation_id, context.generation):
        if not item or len(item.encode("utf-8")) > _DEFAULT_MAX_ID_BYTES or not _TOKEN_RE.fullmatch(item):
            raise LiveSenderError("INVALID_CONTEXT_TOKEN", "Scope/session identifiers are malformed.")
    return SnapshotScope(
        tenant_id=context.tenant_id,
        origin_installation_id=context.origin_installation_id,
        source_kinds=LIVE_SOURCE_KINDS,
        resource_ids=resource_ids,
    )


def _context_fingerprint(context: EdgeLiveContext) -> str:
    payload = {
        "peer_trust_id": context.peer_trust_id,
        "tenant_id": context.tenant_id,
        "origin_installation_id": context.origin_installation_id,
        "endpoint": context.endpoint,
        "tls_fingerprint": context.tls_fingerprint,
        "token_sha256": hashlib.sha256(context.token.encode("utf-8")).hexdigest(),
        "key_version": context.key_version,
        "export_scope": dict(context.export_scope),
        "policy": dict(context.policy) if context.policy is not None else None,
        "ancestors": {str(k): list(v) for k, v in sorted(context.ancestors.items())},
        "signal_resources": dict(sorted(context.signal_resources.items())),
        "model_resources": dict(sorted(context.model_resources.items())),
        "catalog_rev": int(context.catalog_rev),
        "policy_rev": int(context.policy_rev),
        "active_epoch": int(context.active_epoch),
        "generation": context.generation,
        "scope_resource_ids": sorted(str(item) for item in context.scope_resource_ids),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# ---------------------------------------------------------------------------
# Read-only PostgreSQL helpers (no writes, no cutover)
# ---------------------------------------------------------------------------


def _is_postgres_session(session: Any) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def load_edge_live_context(
    session: Any, *, now: datetime | None = None, include_source_maps: bool = True,
) -> EdgeLiveContext | None:
    """Read current Edge peer/scope/policy context using SELECTs only."""
    profile = await fetch_one(
        session,
        "SELECT installation_id, role FROM installation_profile WHERE singleton_id = 1",
        {},
    )
    if profile is None or str(profile.get("role") or "").upper() != "EDGE":
        return None
    trust = await fetch_one(
        session,
        """
        SELECT id, tenant_id, peer_installation_id, peer_tenant_id, peer_endpoint,
               peer_tls_fingerprint, encrypted_token, scopes_json, export_scope_json,
               sync_paused, state, revoked_at, expires_at, key_version
        FROM peer_trust
        WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING')
        LIMIT 1
        """,
        {},
    )
    if trust is None or trust.get("revoked_at") is not None:
        return None
    expires_at = trust.get("expires_at")
    if expires_at is not None and _as_utc(expires_at, field_name="expires_at") <= (now or datetime.now(timezone.utc)):
        return None
    scopes = trust.get("scopes_json") or []
    if isinstance(scopes, str):
        try:
            scopes = json.loads(scopes)
        except ValueError:
            return None
    if not isinstance(scopes, list) or "replication" not in scopes:
        return None
    endpoint = str(trust.get("peer_endpoint") or "").strip()
    fingerprint = str(trust.get("peer_tls_fingerprint") or "").strip()
    if not endpoint or not fingerprint or trust.get("encrypted_token") is None:
        return None
    try:
        token = decrypt_secret(get_settings().data_key, bytes(trust["encrypted_token"]))
    except Exception:
        logger.warning("Live peer token could not be decrypted (secret_unavailable)")
        return None

    tenant_uuid = as_uuid(trust["tenant_id"])
    origin_uuid = as_uuid(profile["installation_id"])
    export_scope = trust.get("export_scope_json") or {"mode": "ALL"}
    if isinstance(export_scope, str):
        try:
            export_scope = json.loads(export_scope)
        except ValueError:
            return None
    if not isinstance(export_scope, dict) or export_scope.get("mode", "ALL") not in {"ALL", "SELECTED"}:
        return None

    policy_row = await fetch_one(
        session,
        "SELECT revision, default_mode, rules_json, origin_installation_id FROM sync_policies "
        "WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_uuid, "oid": origin_uuid},
    )
    policy_rev = int((policy_row or {}).get("revision") or 1)
    rules_raw = (policy_row or {}).get("rules_json") or []
    if isinstance(rules_raw, str):
        try:
            rules_raw = json.loads(rules_raw)
        except ValueError:
            return None
    if not isinstance(rules_raw, list):
        return None
    policy = {
        "revision": policy_rev,
        "default_mode": str((policy_row or {}).get("default_mode") or "LATEST"),
        "rules_json": list(rules_raw),
        "origin_installation_id": str(origin_uuid),
    }

    ancestor_rows = await load_resource_ancestors(session, tenant_uuid)
    ancestors = {str(k): tuple(str(item) for item in v) for k, v in ancestor_rows.items()}
    # Keyed reads already join the source and resource under the current tenant.
    # Session validation and snapshot coverage still require the complete maps.
    signal_resources: dict[str, str] = {}
    model_resources: dict[str, str] = {}
    if include_source_maps:
        signal_rows = await fetch_all(
            session,
            "SELECT id, resource_id FROM signal_definitions WHERE tenant_id = :tid AND status <> 'ARCHIVED'",
            {"tid": tenant_uuid},
        )
        model_rows = await fetch_all(
            session,
            "SELECT id, resource_id FROM output_groups WHERE tenant_id = :tid AND status <> 'ARCHIVED'",
            {"tid": tenant_uuid},
        )
        signal_resources = {str(r["id"]): str(r["resource_id"]) for r in signal_rows if r.get("resource_id")}
        model_resources = {str(r["id"]): str(r["resource_id"]) for r in model_rows if r.get("resource_id")}

    cat_row = await fetch_one(
        session,
        "SELECT current_revision FROM replica_catalog_revision WHERE tenant_id = :tid",
        {"tid": tenant_uuid},
    )
    epoch_row = await fetch_one(
        session,
        "SELECT active_epoch FROM telemetry_generations WHERE tenant_id = :tid",
        {"tid": tenant_uuid},
    )
    catalog_rev = int((cat_row or {}).get("current_revision") or 0)
    active_epoch = max(1, int((epoch_row or {}).get("active_epoch") or 1))
    mode = str(export_scope.get("mode") or "ALL").upper()
    scope_resource_ids = (
        tuple(sorted(str(x) for x in (export_scope.get("resource_ids") or [])))
        if mode == "SELECTED"
        else ()
    )
    return EdgeLiveContext(
        peer_trust_id=str(trust["id"]),
        tenant_id=str(tenant_uuid),
        origin_installation_id=str(origin_uuid),
        endpoint=endpoint,
        tls_fingerprint=fingerprint,
        token=token,
        export_scope=export_scope,
        policy=policy,
        ancestors=ancestors,
        signal_resources=signal_resources,
        model_resources=model_resources,
        catalog_rev=catalog_rev,
        policy_rev=policy_rev,
        active_epoch=active_epoch,
        generation=f"gen-{catalog_rev}-{policy_rev}",
        scope_resource_ids=scope_resource_ids,
        paused=bool(trust.get("sync_paused")),
        key_version=int(trust.get("key_version") or 1),
    )


async def read_pg_live_context(
    session_factory: Callable[[], Any], *, include_source_maps: bool = True,
) -> EdgeLiveContext | None:
    """Read trust, scope, policy and catalog from the same PostgreSQL snapshot."""
    async with session_factory() as session:
        if _is_postgres_session(session):
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        return await load_edge_live_context(session, include_source_maps=include_source_maps)


async def _checked_live_epoch(session: Any, context: EdgeLiveContext) -> int:
    row = await fetch_one(
        session,
        "SELECT active_epoch FROM telemetry_generations WHERE tenant_id = :tid",
        {"tid": as_uuid(context.tenant_id)},
    )
    # Missing generation metadata represents the initial epoch, as in load_edge_live_context.
    epoch = int((row or {}).get("active_epoch") or 1)
    if epoch != context.active_epoch:
        raise LiveSenderResync("CONTEXT_CHANGED", "Telemetry epoch changed before the committed read.")
    return epoch


async def collect_committed_pg_snapshot(
    session: Any,
    *,
    context: EdgeLiveContext,
    limits: LiveSessionLimits,
) -> list[LiveSample]:
    """Read committed latest signal/model state inside the caller's consistent transaction."""
    tenant_uuid = as_uuid(context.tenant_id)
    snapshot_epoch = await _checked_live_epoch(session, context)
    page_size = max(1, min(500, limits.max_snapshot_items))
    max_scan = max(limits.max_snapshot_items * 8, 40_000)
    scanned = 0
    samples: list[LiveSample] = []
    seen: dict[DirtyKey, OrderingVersion] = {}

    def add_sample(sample: LiveSample | None) -> None:
        nonlocal scanned
        scanned += 1
        if scanned > max_scan:
            raise SnapshotTooLarge("SNAPSHOT_SCAN_LIMIT", "Committed snapshot scan exceeded the bounded row limit.")
        if sample is None:
            return
        key = DirtyKey.from_sample(sample)
        version = sample_ordering_key(sample)
        existing = seen.get(key)
        if existing is not None and version <= existing:
            return
        seen[key] = version
        samples.append(sample)
        if len(samples) > limits.max_snapshot_items:
            raise SnapshotTooLarge("SNAPSHOT_ITEM_LIMIT", "Committed snapshot exceeds max_snapshot_items.")

    last_signal_id: str | None = None
    while True:
        sql = """
            SELECT l.signal_id, l.resource_id, l.observation_id, l.event_uid, l.value_json,
                   l.quality, l.event_time, l.received_time, l.source_time, l.last_acquired_at,
                   l.data_epoch, l.source_sequence, l.reason_code
            FROM latest_signal_state l
            JOIN signal_definitions s ON s.id = l.signal_id AND s.tenant_id = l.tenant_id
            JOIN resources r ON r.id = l.resource_id AND r.tenant_id = l.tenant_id
            WHERE l.tenant_id = :tid AND s.status <> 'ARCHIVED' AND r.status <> 'ARCHIVED'
        """
        params: dict[str, Any] = {"tid": tenant_uuid, "lim": page_size}
        if last_signal_id is not None:
            sql += " AND l.signal_id > CAST(:last AS uuid)"
            params["last"] = last_signal_id
        sql += " ORDER BY l.signal_id ASC LIMIT :lim"
        rows = await fetch_all(session, sql, params)
        if not rows:
            break
        for row in rows:
            sample = signal_row_to_live_sample(row)
            resource_id = str(row.get("resource_id") or "")
            authorized = authorize_sample(sample, context, resource_id=resource_id)
            add_sample(authorized)
        if len(rows) < page_size:
            break
        last_signal_id = str(rows[-1]["signal_id"])

    last_group_id: str | None = None
    while True:
        sql = """
            SELECT m.group_id, m.body_text, m.sampled_at, m.error_count, m.updated_at, g.resource_id
            FROM model_state m
            JOIN output_groups g ON g.id = m.group_id AND g.tenant_id = m.tenant_id
            JOIN resources r ON r.id = g.resource_id AND r.tenant_id = g.tenant_id
            WHERE m.tenant_id = :tid AND g.status <> 'ARCHIVED' AND r.status <> 'ARCHIVED'
        """
        params = {"tid": tenant_uuid, "lim": page_size}
        if last_group_id is not None:
            sql += " AND m.group_id > CAST(:last AS uuid)"
            params["last"] = last_group_id
        sql += " ORDER BY m.group_id ASC LIMIT :lim"
        rows = await fetch_all(session, sql, params)
        if not rows:
            break
        for row in rows:
            sample = model_row_to_live_sample(row, context=context, active_epoch=snapshot_epoch)
            add_sample(sample)
        if len(rows) < page_size:
            break
        last_group_id = str(rows[-1]["group_id"])

    return sorted(samples, key=lambda item: (item.source_kind, item.source_id, item.field_path or ""))


async def read_pg_committed_snapshot(
    session_factory: Callable[[], Any],
    *,
    context: EdgeLiveContext,
    limits: LiveSessionLimits,
) -> list[LiveSample]:
    """Consistent committed snapshot read: REPEATABLE READ READ ONLY on PostgreSQL."""
    async with session_factory() as session:
        is_pg = _is_postgres_session(session)
        if is_pg:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        try:
            return await collect_committed_pg_snapshot(session, context=context, limits=limits)
        finally:
            if hasattr(session, "rollback"):
                try:
                    await session.rollback()
                except Exception:
                    pass


async def read_pg_latest_for_keys(
    session_factory: Callable[[], Any],
    *,
    context: EdgeLiveContext,
    keys: Sequence[DirtyKey],
) -> list[LiveSample]:
    """Read-only committed latest refresh for dirty keys (bounded IN lists)."""
    signal_ids = sorted({key.source_id for key in keys if key.source_kind == "signal"})
    model_ids = sorted({key.source_id for key in keys if key.source_kind == "model"})
    if not signal_ids and not model_ids:
        return []
    tenant_uuid = as_uuid(context.tenant_id)
    samples: list[LiveSample] = []
    async with session_factory() as session:
        if _is_postgres_session(session):
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        try:
            epoch = await _checked_live_epoch(session, context)
            for start in range(0, len(signal_ids), 500):
                chunk = [as_uuid(item) for item in signal_ids[start : start + 500]]
                rows = await fetch_all(
                    session,
                    """
                    SELECT l.signal_id, l.resource_id, l.observation_id, l.event_uid, l.value_json,
                           l.quality, l.event_time, l.received_time, l.source_time, l.last_acquired_at,
                           l.data_epoch, l.source_sequence, l.reason_code
                    FROM latest_signal_state l
                    JOIN signal_definitions s ON s.id = l.signal_id AND s.tenant_id = l.tenant_id
                    JOIN resources r ON r.id = l.resource_id AND r.tenant_id = l.tenant_id
                    WHERE l.tenant_id = :tid AND s.status <> 'ARCHIVED' AND r.status <> 'ARCHIVED'
                      AND l.signal_id = ANY(:ids)
                    """,
                    {"tid": tenant_uuid, "ids": chunk},
                )
                for row in rows:
                    sample = signal_row_to_live_sample(row)
                    authorized = authorize_sample(sample, context, resource_id=str(row.get("resource_id") or ""))
                    if authorized is not None:
                        samples.append(authorized)
            for start in range(0, len(model_ids), 500):
                chunk = [as_uuid(item) for item in model_ids[start : start + 500]]
                rows = await fetch_all(
                    session,
                    """
                    SELECT m.group_id, m.body_text, m.sampled_at, m.error_count, m.updated_at, g.resource_id
                    FROM model_state m
                    JOIN output_groups g ON g.id = m.group_id AND g.tenant_id = m.tenant_id
                    JOIN resources r ON r.id = g.resource_id AND r.tenant_id = g.tenant_id
                    WHERE m.tenant_id = :tid AND g.status <> 'ARCHIVED' AND r.status <> 'ARCHIVED'
                      AND m.group_id = ANY(:ids)
                    """,
                    {"tid": tenant_uuid, "ids": chunk},
                )
                for row in rows:
                    sample = model_row_to_live_sample(row, context=context, active_epoch=epoch)
                    if sample is not None:
                        samples.append(sample)
        finally:
            if hasattr(session, "rollback"):
                try:
                    await session.rollback()
                except Exception:
                    pass
    return samples


# ---------------------------------------------------------------------------
# Bounded snapshot/frame builders
# ---------------------------------------------------------------------------


def _encode_validated(message: Any, limits: LiveProtocolLimits) -> bytes:
    encoded = encode_live_message(message, limits=limits)
    decode_live_message(encoded, limits=limits)
    return encoded


def _prepare_snapshot_samples(
    samples: Sequence[LiveSample],
    context: EdgeLiveContext,
    limits: LiveSessionLimits,
) -> list[LiveSample]:
    by_key: dict[DirtyKey, LiveSample] = {}
    for raw_sample in samples:
        if not isinstance(raw_sample, LiveSample):
            raise LiveSenderError("INVALID_SNAPSHOT_ITEM", "Snapshot enumeration returned a non-LiveSample item.")
        _validate_sample_times(raw_sample)
        authorized = authorize_sample(raw_sample, context)
        if authorized is None:
            continue
        key = DirtyKey.from_sample(authorized)
        version = sample_ordering_key(authorized)
        existing = by_key.get(key)
        if existing is not None:
            existing_version = sample_ordering_key(existing)
            if version == existing_version:
                if existing != authorized:
                    raise LiveVersionConflict(
                        "CONFLICTING_SNAPSHOT_VERSION",
                        "Snapshot contains the same source version with conflicting content.",
                    )
                continue
            if version < existing_version:
                continue
        by_key[key] = authorized
        if len(by_key) > limits.max_snapshot_items:
            raise SnapshotTooLarge("SNAPSHOT_ITEM_LIMIT", "Snapshot exceeds max_snapshot_items.")
    return sorted(by_key.values(), key=lambda item: (item.source_kind, item.source_id, item.field_path or ""))


def _build_snapshot_messages(
    *,
    session: str,
    snapshot_id: str,
    generation: str,
    catalog_rev: int,
    policy_rev: int,
    scope: SnapshotScope,
    checkpoint: dict[str, Any],
    samples: Sequence[LiveSample],
    limits: LiveProtocolLimits,
) -> tuple[SnapshotBegin, list[SnapshotChunk], SnapshotEnd]:
    session_limits = limits.session
    if len(samples) > session_limits.max_snapshot_items:
        raise SnapshotTooLarge("SNAPSHOT_ITEM_LIMIT", "Snapshot exceeds max_snapshot_items.")
    max_items = max(1, session_limits.max_items_per_frame)
    max_chunks = session_limits.max_snapshot_chunks
    max_snapshot_bytes = session_limits.max_snapshot_bytes
    chunks: list[SnapshotChunk] = []
    total_chunk_bytes = 0
    current: list[LiveSample] = []

    def envelope() -> SnapshotChunk:
        # The real SHA-256 hex digest has the same wire width. Rebuild on
        # every split because the decimal chunk index can grow by one byte.
        return SnapshotChunk(
            session=session,
            snapshot_id=snapshot_id,
            generation=generation,
            catalog_rev=catalog_rev,
            policy_rev=policy_rev,
            index=len(chunks),
            chunk_hash="0" * 64,
            items=(),
        )

    def finalize_current() -> None:
        nonlocal total_chunk_bytes
        if not current:
            return
        if len(chunks) >= max_chunks:
            raise SnapshotTooLarge("SNAPSHOT_CHUNK_LIMIT", "Snapshot exceeds max_snapshot_chunks.")
        chunk = replace(header, chunk_hash=snapshot_chunk_hash(header.index, current), items=tuple(current))
        try:
            chunk_bytes = len(_encode_validated(chunk, limits))
        except LiveProtocolError as exc:
            raise SnapshotTooLarge(
                "SNAPSHOT_ITEM_TOO_LARGE", f"Snapshot item exceeds protocol limits ({exc.code})."
            ) from exc
        if total_chunk_bytes + chunk_bytes > max_snapshot_bytes:
            raise SnapshotTooLarge("SNAPSHOT_BYTE_LIMIT", "Snapshot exceeds max_snapshot_bytes.")
        total_chunk_bytes += chunk_bytes
        chunks.append(chunk)
        current.clear()

    # Canonical UTF-8 JSON writes [] for the empty list and one comma
    # between items. Size each sample once, then validate the complete chunk.
    header = envelope()
    current_bytes = header_bytes = len(encode_live_message(header, limits=limits))
    for sample in samples:
        try:
            singleton = encode_live_message(replace(header, items=(sample,)), limits=limits)
        except LiveProtocolError as exc:
            raise SnapshotTooLarge(
                "SNAPSHOT_ITEM_TOO_LARGE", f"A single snapshot item exceeds protocol limits ({exc.code})."
            ) from exc
        item_bytes = len(singleton) - header_bytes
        extra = item_bytes + int(bool(current))
        if current and (len(current) >= max_items or current_bytes + extra > session_limits.max_frame_bytes):
            finalize_current()
            header = envelope()
            current_bytes = header_bytes = len(encode_live_message(header, limits=limits))
            extra = item_bytes
        if current_bytes + extra > session_limits.max_frame_bytes:
            raise SnapshotTooLarge("SNAPSHOT_ITEM_TOO_LARGE", "A single snapshot item exceeds frame byte limit.")
        if total_chunk_bytes + current_bytes + extra > max_snapshot_bytes:
            raise SnapshotTooLarge("SNAPSHOT_BYTE_LIMIT", "Snapshot exceeds max_snapshot_bytes.")
        current.append(sample)
        current_bytes += extra
    finalize_current()

    counts_by_kind = {"signal": 0, "model": 0}
    for sample in samples:
        counts_by_kind[sample.source_kind] += 1
    manifest = SnapshotManifest(
        total_items=len(samples),
        chunk_count=len(chunks),
        content_hash=snapshot_content_hash(samples),
        counts_by_kind=counts_by_kind,
    )
    begin = SnapshotBegin(
        session=session,
        snapshot_id=snapshot_id,
        generation=generation,
        catalog_rev=catalog_rev,
        policy_rev=policy_rev,
        scope=scope,
        checkpoint=checkpoint,
        expected_chunks=len(chunks),
    )
    end = SnapshotEnd(
        session=session,
        snapshot_id=snapshot_id,
        generation=generation,
        catalog_rev=catalog_rev,
        policy_rev=policy_rev,
        checkpoint=checkpoint,
        complete=True,
        manifest=manifest,
    )
    _encode_validated(begin, limits)
    _encode_validated(end, limits)
    return begin, chunks, end


# ---------------------------------------------------------------------------
# Sender session and loop
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _SessionState:
    session: str
    catalog_rev: int
    policy_rev: int
    generation: str
    limits: LiveProtocolLimits
    credits_items: int
    credits_bytes: int
    frame_seq: int = 0
    in_flight: dict[int, _InFlightFrame] = field(default_factory=dict)
    in_flight_versions: set[tuple[DirtyKey, OrderingVersion]] = field(default_factory=set)
    phase: str = "snapshot_pending"
    snapshot_id: str | None = None
    snapshot_generation: str | None = None
    snapshot_deadline: float = 0.0
    pending_snapshot_baseline: dict[DirtyKey, LiveSample] = field(default_factory=dict)
    last_confirmed: dict[DirtyKey, LiveSample] = field(default_factory=dict)
    last_tx: float = field(default_factory=time.monotonic)
    ping_nonce: str | None = None
    ping_sent_at: float | None = None
    nonce_seq: int = 0
    next_context_check: float = 0.0
    next_reconcile: float = 0.0

    def has_send_capacity(self) -> bool:
        return (
            len(self.in_flight) < self.limits.session.max_in_flight_frames
            and self.credits_items > 0
            and self.credits_bytes > 0
        )


class EdgeLiveSender:
    """Single bounded Edge Live sender over WSS; no implicit database writes."""

    def __init__(
        self,
        callbacks: LiveSenderCallbacks,
        *,
        config: LiveSenderConfig | None = None,
        dirty: BoundedDirtyBuffer | None = None,
        connect: Callable[[str, str, str], Awaitable[Any]] | None = None,
        stop_event: asyncio.Event | None = None,
        sleep_func: Callable[[float], Awaitable[Any]] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.callbacks = callbacks
        self.config = config or LiveSenderConfig()
        self.dirty = dirty or BoundedDirtyBuffer(max_keys=self.config.max_dirty_keys)
        self._connect = connect or connect_live_peer
        self.stop_event = stop_event
        self._sleep_func = sleep_func
        self._rng = rng or random.Random()
        self.stats = LiveSenderStats()
        self._dirty_ready = asyncio.Event()
        if live_trace.ENABLED:
            self._trace_tenant: str | None = None
            self._trace_state: _SessionState | None = None
            self._trace_sending: set[tuple[DirtyKey, OrderingVersion]] = set()
            self.dirty._trace_replace = self._trace_replacement

    def _trace_replacement(self, previous: DirtyEntry, replacement: LiveSample) -> None:
        # Pending means no send is active for this version in the current session.
        # It says nothing about a previous session or eventual delivery.
        try:
            if self._trace_tenant is None:
                return
            key = (previous.key, previous.version)
            state = self._trace_state
            if state is None:
                status = "UNKNOWN"
            elif key in self._trace_sending or key in state.in_flight_versions:
                status = "IN_FLIGHT"
            else:
                status = "PENDING"
            live_trace.replaced(self._trace_tenant, previous.sample, replacement, status)
        except Exception:
            # Opt-in diagnostics must never affect dirty-map behavior.
            return

    def mark_dirty(
        self,
        sample: LiveSample,
        *,
        resource_id: str | None = None,
        generation: str | None = None,
    ) -> bool:
        before = self.dirty.coalesced
        accepted = self.dirty.mark(sample, resource_id=resource_id, generation=generation)
        if self.dirty.coalesced > before:
            self.stats.items_coalesced += 1
        if accepted or self.dirty.overflow:
            self._dirty_ready.set()
        return accepted

    async def run(self) -> LiveSenderStats:
        """One outer loop with bounded reconnect backoff and one session at a time."""
        attempts = 0
        while not (self.stop_event is not None and self.stop_event.is_set()):
            try:
                context = await self.callbacks.load_context()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats.last_error = self._error_code(exc)
                attempts += 1
                logger.warning("Live sender context load failed (%s)", self.stats.last_error)
                await self._sleep_backoff(attempts)
                continue
            if context is None or context.paused:
                self.stats.paused_skips += 1
                await self._sleep(self.config.idle_wait_s)
                continue
            _prune_dirty_for_context(self.dirty, context, self.stats)
            ws = None
            before_handshake = self.stats.successful_handshakes
            try:
                ws = await self._connect(context.endpoint, context.tls_fingerprint, context.token)
                await self.run_session(ws, context)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                code = self._error_code(exc)
                self.stats.last_error = code
                logger.warning("Live sender session ended (%s)", code)
                if code in {"NOT_PAIRED", "LIVE_PAUSED"}:
                    self.stats.paused_skips += 1
                    await self._sleep(self.config.idle_wait_s)
                else:
                    handshook = self.stats.successful_handshakes > before_handshake
                    self.stats.reconnects += 1
                    if code in {"REMOTE_RESYNC", "CONTEXT_CHANGED", "DIRTY_OVERFLOW"}:
                        self.stats.resyncs += 1
                    attempts = 0 if handshook else attempts + 1
                    await self._sleep_backoff(max(1, attempts) if handshook else attempts)
            finally:
                if ws is not None:
                    await self._close_socket(ws)
        return self.stats

    async def run_session(self, ws: Any, context: EdgeLiveContext) -> None:
        """Run one authenticated WSS session until stopped or resync/error is required."""
        if not live_trace.ENABLED:
            return await self._run_session(ws, context)
        self._trace_tenant = context.tenant_id
        try:
            return await self._run_session(ws, context)
        finally:
            self._trace_tenant = None
            self._trace_state = None
            self._trace_sending.clear()

    async def _run_session(self, ws: Any, context: EdgeLiveContext) -> None:
        default_limits = LiveProtocolLimits()
        hello = Hello(
            catalog_rev=int(context.catalog_rev),
            policy_rev=int(context.policy_rev),
            capabilities=tuple(self.config.capabilities),
        )
        await self._send_encoded(ws, hello, default_limits)
        try:
            first_raw = await self._recv_ws(ws, self.config.handshake_timeout_s)
        except TimeoutError as exc:
            raise LiveSenderError("HANDSHAKE_TIMEOUT", "Timed out waiting for ACCEPT.") from exc
        first = decode_live_message(first_raw, limits=default_limits)
        if isinstance(first, ResyncRequired):
            # A rejected HELLO has not opened a session or acknowledged any data.
            if first.reason in {"LIVE_HELLO_REQUIRED", ErrorCode.UNKNOWN_FIELD, ErrorCode.UNSUPPORTED_PROTOCOL_VERSION}:
                raise LiveSenderError("INCOMPATIBLE_CAPABILITIES", "Center rejected the Live v1 handshake.")
            raise LiveSenderResync("REMOTE_RESYNC", "Center requested resync before the Live handshake completed.")
        if not isinstance(first, Accept):
            raise LiveSenderError("EXPECTED_ACCEPT", "Center did not return ACCEPT as the first frame.")
        session_limits = self._negotiate_accept(first, context)
        limits = LiveProtocolLimits(session=session_limits)
        _scope_for(context, session_limits)
        now = time.monotonic()
        state = _SessionState(
            session=first.session,
            catalog_rev=first.catalog_rev,
            policy_rev=first.policy_rev,
            generation=context.generation,
            limits=limits,
            credits_items=session_limits.max_credit_items,
            credits_bytes=session_limits.max_credit_bytes,
            last_tx=now,
            next_context_check=now + max(self.config.scope_revalidate_s, 0.0),
            next_reconcile=now + max(self.config.reconcile_interval_s, 0.0),
        )
        if live_trace.ENABLED:
            self._trace_state = state
        self.stats.successful_handshakes += 1
        _prune_dirty_for_context(self.dirty, context, self.stats)
        context_fingerprint = _context_fingerprint(context)
        poll_s = max(0.001, self.config.flush_interval_ms / 1000.0)

        while not (self.stop_event is not None and self.stop_event.is_set()):
            now = time.monotonic()
            if now >= state.next_context_check:
                context, context_fingerprint = await self._refresh_context(context, context_fingerprint, state)
            if state.phase == "snapshot_pending":
                await self._send_snapshot(ws, context, state)
                continue
            if state.phase == "snapshot_waiting_ack":
                timeout = max(0.001, min(poll_s, state.snapshot_deadline - now))
                try:
                    raw = await self._recv_ws(ws, timeout)
                except TimeoutError:
                    if time.monotonic() >= state.snapshot_deadline:
                        raise LiveSenderResync("SNAPSHOT_ACK_TIMEOUT", "Timed out waiting for SnapshotAck.") from None
                    continue
                await self._handle_incoming(ws, raw, state=state, context=context)
                continue

            # streaming phase
            if now >= state.next_reconcile:
                await self._reconcile_latest(context)
                state.next_reconcile = now + max(self.config.reconcile_interval_s, 0.001)
            if self.dirty.overflow:
                raise LiveSenderResync("DIRTY_OVERFLOW", "Bounded dirty buffer overflowed; resnapshot required.")

            self._dirty_ready.clear()
            await self._flush_dirty(ws, context, state)
            now = time.monotonic()
            if state.ping_sent_at is not None and now - state.ping_sent_at >= self.config.heartbeat_timeout_s:
                raise LiveSenderError("HEARTBEAT_TIMEOUT", "Live socket missed heartbeat PONG.")
            if (
                state.ping_sent_at is None
                and not state.in_flight
                and now - state.last_tx >= self.config.heartbeat_interval_s
            ):
                state.nonce_seq += 1
                state.ping_nonce = f"n-{state.nonce_seq}"
                state.ping_sent_at = now
                state.last_tx = now
                await self._send_encoded(ws, Ping(session=state.session, nonce=state.ping_nonce), state.limits)

            timeout = poll_s
            if state.in_flight:
                oldest = min(frame.sent_at for frame in state.in_flight.values())
                remaining = self.config.ack_timeout_s - (time.monotonic() - oldest)
                if remaining <= 0:
                    raise LiveSenderResync("ACK_TIMEOUT", "Timed out waiting for a Live frame ACK.")
                timeout = min(timeout, max(0.001, remaining))
            if state.ping_sent_at is not None:
                remaining = self.config.heartbeat_timeout_s - (time.monotonic() - state.ping_sent_at)
                if remaining <= 0:
                    raise LiveSenderError("HEARTBEAT_TIMEOUT", "Live socket missed heartbeat PONG.")
                timeout = min(timeout, max(0.001, remaining))
            try:
                if state.has_send_capacity():
                    raw = await self._recv_until_dirty(ws, timeout)
                else:
                    raw = await self._recv_ws(ws, timeout)
            except TimeoutError:
                continue
            await self._handle_incoming(ws, raw, state=state, context=context)

    async def _reconcile_latest(self, context: EdgeLiveContext) -> None:
        """A full enumeration already includes dirty keys. Never read both in one pass."""
        enumerate_latest = self.callbacks.enumerate_latest
        load_latest = self.callbacks.load_latest
        try:
            if enumerate_latest is not None:
                samples = await enumerate_latest(context)
            elif load_latest is not None and len(self.dirty):
                samples = await load_latest(context, self.dirty.keys())
            else:
                return
        except (asyncio.CancelledError, LiveSenderResync):
            raise
        except Exception as exc:
            code = "LATEST_ENUMERATION_FAILED" if enumerate_latest is not None else "LATEST_REFRESH_FAILED"
            raise LiveSenderError(code, f"Committed latest read failed ({self._error_code(exc)}).") from exc
        self._mark_callback_samples(samples)

    async def _recv_until_dirty(self, ws: Any, timeout: float) -> Any:
        """Wake on a committed sample while the send window is open. Never lose a simultaneous ACK."""
        receive = asyncio.create_task(ws.recv())
        dirty = asyncio.create_task(self._dirty_ready.wait())
        try:
            await asyncio.wait((receive, dirty), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (receive, dirty):
                if not task.done():
                    task.cancel()
            await asyncio.gather(receive, dirty, return_exceptions=True)
        if receive.cancelled():
            raise TimeoutError
        return receive.result()

    def _negotiate_accept(self, accept: Accept, context: EdgeLiveContext) -> LiveSessionLimits:
        # Extension tokens alone never enable a new wire format. Both endpoints
        # must advertise the mandatory v1 capability before a snapshot starts.
        agreed = set(self.config.capabilities).intersection(accept.capabilities)
        missing = REQUIRED_CAPABILITIES - agreed
        if missing:
            raise LiveSenderError(
                "INCOMPATIBLE_CAPABILITIES",
                f"Missing shared Live capabilities: {','.join(sorted(missing))}.",
            )
        if int(accept.catalog_rev) != int(context.catalog_rev) or int(accept.policy_rev) != int(context.policy_rev):
            raise LiveSenderResync(
                "NEGOTIATED_REVISION_MISMATCH",
                "Center ACCEPT revisions differ from the current Edge catalog/policy revision.",
            )
        return accept.limits

    async def _refresh_context(
        self,
        context: EdgeLiveContext,
        fingerprint: str,
        state: _SessionState,
    ) -> tuple[EdgeLiveContext, str]:
        state.next_context_check = time.monotonic() + max(self.config.scope_revalidate_s, 0.01)
        fresh = await self.callbacks.load_context()
        if fresh is None:
            raise LiveSenderError("NOT_PAIRED", "Edge has no active Live peer trust.")
        if fresh.paused:
            raise LiveSenderError("LIVE_PAUSED", "Live replication is paused for this peer.")
        fresh_fingerprint = _context_fingerprint(fresh)
        if fresh_fingerprint != fingerprint:
            raise LiveSenderResync(
                "CONTEXT_CHANGED",
                "Scope, policy, credentials, generation or epoch changed; session resync required.",
            )
        _prune_dirty_for_context(self.dirty, fresh, self.stats)
        return fresh, fresh_fingerprint

    async def _send_snapshot(self, ws: Any, context: EdgeLiveContext, state: _SessionState) -> None:
        session_limits = state.limits.session
        if self.callbacks.read_snapshot is not None:
            raw_samples = await self.callbacks.read_snapshot(context, session_limits)
        elif self.callbacks.session_factory is not None:
            raw_samples = await read_pg_committed_snapshot(
                self.callbacks.session_factory,
                context=context,
                limits=session_limits,
            )
        else:
            raise LiveSenderError("NO_SNAPSHOT_READER", "No snapshot enumeration callback or session factory provided.")
        samples = _prepare_snapshot_samples(raw_samples, context, session_limits)
        self.dirty.drop_covered(samples)
        snapshot_id = f"snap-{uuid4().hex}"
        checkpoint = build_snapshot_checkpoint(
            context=context,
            samples=samples,
            catalog_rev=state.catalog_rev,
            policy_rev=state.policy_rev,
            dirty_seq=int(self.dirty.sequence),
        )
        scope = _scope_for(context, session_limits)
        begin, chunks, end = _build_snapshot_messages(
            session=state.session,
            snapshot_id=snapshot_id,
            generation=context.generation,
            catalog_rev=state.catalog_rev,
            policy_rev=state.policy_rev,
            scope=scope,
            checkpoint=checkpoint,
            samples=samples,
            limits=state.limits,
        )
        await self._send_encoded(ws, begin, state.limits)
        for chunk in chunks:
            await self._send_encoded(ws, chunk, state.limits, trace_tenant=context.tenant_id)
        await self._send_encoded(ws, end, state.limits)
        state.phase = "snapshot_waiting_ack"
        state.snapshot_id = snapshot_id
        state.snapshot_generation = context.generation
        state.snapshot_deadline = time.monotonic() + min(
            self.config.snapshot_ack_timeout_s,
            session_limits.snapshot_ttl_ms / 1000.0,
        )
        state.pending_snapshot_baseline = {DirtyKey.from_sample(sample): sample for sample in samples}
        state.last_tx = time.monotonic()
        self.stats.snapshots_sent += 1

    async def _flush_dirty(self, ws: Any, context: EdgeLiveContext, state: _SessionState) -> int:
        sent = 0
        while state.has_send_capacity():
            frame = self._build_next_data_frame(context, state)
            if frame is None:
                break
            message, encoded, _chosen, versions, dirty_keys = frame
            if live_trace.ENABLED:
                sending = set(versions.items())
                self._trace_sending.update(sending)
                try:
                    await self._send_encoded(ws, message, state.limits, encoded=encoded, trace_tenant=context.tenant_id)
                finally:
                    self._trace_sending.difference_update(sending)
            else:
                await self._send_encoded(ws, message, state.limits, encoded=encoded, trace_tenant=context.tenant_id)
            state.frame_seq = message.frame_seq
            state.credits_items = max(0, state.credits_items - len(message.items))
            state.credits_bytes = max(0, state.credits_bytes - len(encoded))
            state.in_flight[message.frame_seq] = _InFlightFrame(
                frame_seq=message.frame_seq,
                items=tuple(message.items),
                versions=versions,
                sent_at=time.monotonic(),
            )
            for key, version in versions.items():
                state.in_flight_versions.add((key, version))
            self.dirty.mark_sent(dirty_keys)
            state.last_tx = time.monotonic()
            self.stats.frames_sent += 1
            self.stats.items_sent += len(message.items)
            sent += 1
        return sent

    def _build_next_data_frame(
        self,
        context: EdgeLiveContext,
        state: _SessionState,
    ) -> tuple[Delta | Observed, bytes, list[LiveSample], dict[DirtyKey, OrderingVersion], list[DirtyKey]] | None:
        candidates: list[tuple[DirtyEntry, LiveSample, OrderingVersion]] = []
        for entry in self.dirty.entries():
            if entry.generation is not None and entry.generation != context.generation:
                continue
            # mark() already computed the ordering key. Authorization may
            # redact a model value, never its ordering evidence. Only the
            # exact version awaiting ACK is ineligible for another send.
            version = entry.version
            if (entry.key, version) in state.in_flight_versions:
                continue
            resource_id = _entry_resource_id(entry, context)
            sample = authorize_sample(entry.sample, context, resource_id=resource_id)
            if sample is None:
                self.dirty.drop_exact(entry.key, entry.version)
                if entry.key.field_path is not None:
                    self.stats.invalid_items_skipped += 1
                else:
                    self.stats.items_pruned += 1
                continue
            baseline = state.last_confirmed.get(entry.key)
            if baseline is not None and version <= sample_ordering_key(baseline):
                self.dirty.drop_exact(entry.key, entry.version)
                continue
            candidates.append((entry, sample, version))
        if not candidates:
            return None

        budget_items = min(state.limits.session.max_items_per_frame, state.credits_items)
        budget_bytes = min(state.limits.session.max_frame_bytes, state.credits_bytes)
        # Most frames consist entirely of scalar signals. Validate a bounded
        # batch once; retry with individual sizing for byte pressure, malformed
        # input and variable-sized values (including nested model bodies).
        first, first_sample, _ = candidates[0]
        first_observed = self._is_observed(first_sample, state.last_confirmed.get(first.key))
        matching = (
            (entry.key, sample, version)
            for entry, sample, version in candidates
            if self._is_observed(sample, state.last_confirmed.get(entry.key)) == first_observed
        )
        batch = list(islice(matching, budget_items))
        if not batch:
            return None
        # A few short status strings are common in signal batches. Bound
        # speculative encoding by one frame of escaped string data (JSON
        # control characters can expand to six bytes). Large values and
        # model bodies still use incremental sizing below.
        char_budget = budget_bytes // 6
        for _, sample, _ in batch:
            if type(sample.value) is str:
                char_budget -= len(sample.value)
                if char_budget < 0:
                    break
            elif type(sample.value) not in (int, float, bool, type(None)):
                break
        else:
            frame_type = Observed if first_observed else Delta
            message = frame_type(
                state.session, state.frame_seq + 1, state.catalog_rev, state.policy_rev,
                tuple(sample for _, sample, _ in batch),
            )
            try:
                encoded = _encode_validated(message, state.limits)
            except LiveProtocolError:
                pass
            else:
                if len(encoded) <= budget_bytes:
                    sent = {key: version for key, _, version in batch}
                    return message, encoded, list(message.items), sent, list(sent)

        items: list[LiveSample] = []
        versions: dict[DirtyKey, OrderingVersion] = {}
        header: Delta | Observed | None = None
        current_bytes = header_bytes = 0
        for entry, sample, version in candidates:
            if len(items) >= budget_items:
                break
            observed = self._is_observed(sample, state.last_confirmed.get(entry.key))
            if header is None:
                message_cls = Observed if observed else Delta
                header = message_cls(
                    session=state.session,
                    frame_seq=state.frame_seq + 1,
                    catalog_rev=state.catalog_rev,
                    policy_rev=state.policy_rev,
                    items=(),
                )
                current_bytes = header_bytes = len(encode_live_message(header, limits=state.limits))
            elif observed != isinstance(header, Observed):
                continue
            # Avoid re-encoding and parsing every growing prefix. Validate
            # singleton items so a malformed neighbor cannot stall the queue.
            try:
                singleton = _encode_validated(replace(header, items=(sample,)), state.limits)
            except LiveProtocolError as exc:
                self.dirty.drop_exact(entry.key, version)
                self._count_invalid_candidate(entry, exc)
                if not items:
                    header = None
                continue
            extra = len(singleton) - header_bytes + int(bool(items))
            if current_bytes + extra > budget_bytes:
                break
            items.append(sample)
            versions[entry.key] = version
            current_bytes += extra
        if not items or header is None:
            return None
        message = replace(header, items=tuple(items))
        encoded = _encode_validated(message, state.limits)
        if len(encoded) > budget_bytes:
            raise LiveSenderResync("FRAME_BYTE_LIMIT", "Encoded frame exceeds available credit.")
        return message, encoded, items, versions, list(versions)

    @staticmethod
    def _is_observed(sample: LiveSample, baseline: LiveSample | None) -> bool:
        if baseline is None:
            return False
        return (
            sample.source_kind == baseline.source_kind
            and sample.field_path == baseline.field_path
            and sample.value == baseline.value
            and sample.quality == baseline.quality
        )

    def _count_invalid_candidate(self, entry: DirtyEntry, exc: LiveProtocolError) -> None:
        code = str(exc.code)
        if code in {
            ErrorCode.FRAME_TOO_LARGE.value,
            ErrorCode.ITEMS_LIMIT_EXCEEDED.value,
            ErrorCode.STRING_TOO_LONG.value,
            ErrorCode.PAYLOAD_TOO_DEEP.value,
            ErrorCode.PAYLOAD_TOO_WIDE.value,
            ErrorCode.VALUE_OUT_OF_RANGE.value,
        }:
            self.stats.oversized_items_skipped += 1
        else:
            self.stats.invalid_items_skipped += 1
        logger.warning("Dropped invalid Live item %s (%s)", entry.key.source_kind, code)

    async def _handle_incoming(
        self,
        ws: Any,
        raw: Any,
        *,
        state: _SessionState,
        context: EdgeLiveContext,
    ) -> None:
        message = decode_live_message(raw, limits=state.limits)
        if isinstance(message, SnapshotAck):
            await self._handle_snapshot_ack(message, state=state, context=context)
            return
        if isinstance(message, Ping):
            if message.session is not None and message.session != state.session:
                raise LiveSenderError("SESSION_MISMATCH", "PING session does not match the negotiated session.")
            await self._send_encoded(ws, Pong(session=state.session, nonce=message.nonce), state.limits)
            state.last_tx = time.monotonic()
            return
        if isinstance(message, Pong):
            self._handle_pong(message, state)
            return
        if isinstance(message, Credit):
            if message.session != state.session:
                raise LiveSenderError("SESSION_MISMATCH", "CREDIT session does not match the negotiated session.")
            state.credits_items = min(message.credit_items, state.limits.session.max_credit_items)
            state.credits_bytes = min(message.credit_bytes, state.limits.session.max_credit_bytes)
            return
        if isinstance(message, LiveAck):
            await self._handle_live_ack(message, state=state, context=context)
            return
        if isinstance(message, ResyncRequired):
            if message.session != state.session:
                raise LiveSenderError("SESSION_MISMATCH", "RESYNC_REQUIRED session does not match.")
            raise LiveSenderResync("REMOTE_RESYNC", f"Center requested resync ({message.reason}).")
        raise LiveSenderError("UNEXPECTED_MESSAGE", f"Unexpected {type(message).__name__} frame received by Edge sender.")

    def _handle_pong(self, message: Pong, state: _SessionState) -> None:
        if message.session is not None and message.session != state.session:
            raise LiveSenderError("SESSION_MISMATCH", "PONG session does not match the negotiated session.")
        if state.ping_sent_at is None:
            return
        if message.nonce != state.ping_nonce:
            raise LiveSenderError("INVALID_PONG", "PONG nonce does not match the outstanding PING.")
        state.ping_nonce = None
        state.ping_sent_at = None

    async def _handle_snapshot_ack(
        self,
        ack: SnapshotAck,
        *,
        state: _SessionState,
        context: EdgeLiveContext,
    ) -> None:
        if state.phase != "snapshot_waiting_ack" or state.snapshot_id is None:
            raise LiveSenderError("UNEXPECTED_SNAPSHOT_ACK", "No snapshot is awaiting acknowledgement.")
        if ack.session != state.session:
            raise LiveSenderError("SNAPSHOT_ACK_MISMATCH", "SnapshotAck session does not match.")
        if ack.snapshot_id != state.snapshot_id:
            raise LiveSenderError("SNAPSHOT_ACK_MISMATCH", "SnapshotAck snapshot_id does not match.")
        if ack.generation != state.snapshot_generation:
            raise LiveSenderError("SNAPSHOT_ACK_MISMATCH", "SnapshotAck generation does not match.")
        if ack.ack_kind != AckKind.APPLIED.value:
            raise LiveSenderError("SNAPSHOT_ACK_MISMATCH", "SnapshotAck ack_kind must be APPLIED.")
        if not state.pending_snapshot_baseline:
            raise LiveSenderError(
                "SNAPSHOT_EMPTY",
                "Empty snapshot cannot activate Live streaming until receiver coverage validation is approved.",
            )
        if self.callbacks.on_snapshot_applied is not None:
            await self.callbacks.on_snapshot_applied(context, ack)
        state.credits_items = min(ack.credit_items, state.limits.session.max_credit_items)
        state.credits_bytes = min(ack.credit_bytes, state.limits.session.max_credit_bytes)
        state.last_confirmed = dict(state.pending_snapshot_baseline)
        state.pending_snapshot_baseline = {}
        self.dirty.clear_overflow()
        self.dirty.drop_covered(list(state.last_confirmed.values()))
        state.phase = "streaming"
        state.snapshot_id = None
        state.snapshot_generation = None
        state.last_tx = time.monotonic()
        self.stats.snapshots_applied += 1

    async def _handle_live_ack(
        self,
        ack: LiveAck,
        *,
        state: _SessionState,
        context: EdgeLiveContext,
    ) -> None:
        if ack.session != state.session:
            raise LiveSenderError("SESSION_MISMATCH", "LIVE_ACK session does not match the negotiated session.")
        frame = state.in_flight.get(ack.frame_seq)
        if frame is None:
            raise LiveSenderError("UNKNOWN_FRAME_SEQ", "LIVE_ACK frame_seq is not in flight.")
        kind = str(ack.ack_kind)
        if kind == AckKind.STAGED.value:
            state.credits_items = min(ack.credit_items, state.limits.session.max_credit_items)
            state.credits_bytes = min(ack.credit_bytes, state.limits.session.max_credit_bytes)
            self.stats.frames_staged += 1
            return
        if kind in {AckKind.APPLIED.value, AckKind.DUPLICATE.value}:
            if self.callbacks.on_frame_applied is not None:
                await self.callbacks.on_frame_applied(context, ack, frame.items)
            state.in_flight.pop(ack.frame_seq, None)
            by_key = {DirtyKey.from_sample(item): item for item in frame.items}
            for key, version in frame.versions.items():
                state.in_flight_versions.discard((key, version))
                sent_sample = by_key.get(key)
                baseline = state.last_confirmed.get(key)
                if sent_sample is not None and (baseline is None or version >= sample_ordering_key(baseline)):
                    state.last_confirmed[key] = sent_sample
            self.dirty.ack_applied(frame.versions)
            state.credits_items = min(ack.credit_items, state.limits.session.max_credit_items)
            state.credits_bytes = min(ack.credit_bytes, state.limits.session.max_credit_bytes)
            if kind == AckKind.DUPLICATE.value:
                self.stats.frames_duplicate += 1
            else:
                self.stats.frames_applied += 1
            return
        if kind == AckKind.REJECTED.value:
            if self.callbacks.on_frame_rejected is not None:
                await self.callbacks.on_frame_rejected(context, ack)
            state.in_flight.pop(ack.frame_seq, None)
            for key, version in frame.versions.items():
                state.in_flight_versions.discard((key, version))
                self.dirty.drop_exact(key, version)
            state.credits_items = min(ack.credit_items, state.limits.session.max_credit_items)
            state.credits_bytes = min(ack.credit_bytes, state.limits.session.max_credit_bytes)
            self.stats.frames_rejected += 1
            return
        raise LiveSenderError("INVALID_ACK_KIND", "Unsupported LIVE_ACK ack_kind.")

    def _mark_callback_samples(self, samples: Sequence[LiveSample]) -> None:
        for sample in samples:
            try:
                before = self.dirty.coalesced
                self.dirty.mark(sample)
                if self.dirty.coalesced > before:
                    self.stats.items_coalesced += 1
            except LiveVersionConflict:
                raise
            except LiveSenderError:
                self.stats.invalid_items_skipped += 1

    async def _send_encoded(
        self,
        ws: Any,
        message: Any,
        limits: LiveProtocolLimits,
        *,
        encoded: bytes | None = None,
        trace_tenant: str | None = None,
    ) -> None:
        payload = encoded if encoded is not None else _encode_validated(message, limits)
        sent_us = time.time_ns() // 1000 if live_trace.ENABLED and trace_tenant is not None else None
        try:
            await asyncio.wait_for(ws.send(payload), timeout=self.config.send_timeout_s)
            if sent_us is not None:
                live_trace.frame(trace_tenant, message.items, snapshot=isinstance(message, SnapshotChunk), sent_us=sent_us)
        except TimeoutError as exc:
            raise LiveSenderError("SEND_TIMEOUT", "Timed out sending a Live frame.") from exc

    @staticmethod
    async def _recv_ws(ws: Any, timeout: float) -> Any:
        return await asyncio.wait_for(ws.recv(), timeout=max(0.001, timeout))

    async def _close_socket(self, ws: Any) -> None:
        close = getattr(ws, "close", None)
        if close is None:
            return
        try:
            await asyncio.wait_for(close(), timeout=2.0)
        except Exception:
            pass

    async def _sleep(self, delay: float) -> None:
        if self._sleep_func is not None:
            await self._sleep_func(max(0.0, delay))
            return
        if delay <= 0:
            return
        if self.stop_event is not None:
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=delay)
            except TimeoutError:
                pass
        else:
            await asyncio.sleep(delay)

    async def _sleep_backoff(self, attempts: int) -> None:
        base = min(
            self.config.max_backoff_s,
            self.config.min_backoff_s * (2 ** min(max(attempts - 1, 0), 10)),
        )
        jittered = min(self.config.max_backoff_s, max(0.0, base * self._rng.uniform(0.8, 1.2)))
        await self._sleep(jittered)

    @staticmethod
    def _error_code(exc: BaseException) -> str:
        code = getattr(exc, "code", None)
        if code:
            return str(code)[:64]
        return type(exc).__name__[:64]
