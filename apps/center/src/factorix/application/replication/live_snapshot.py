"""Bounded in-memory Center snapshot staging validator (P0 §8.4; no DB/socket I/O).

Center DB/apply remains outside this module. One LiveSnapshotStage instance belongs to one
peer/session; it validates and stages chunks, enforces TTL/count/scope/revision/hash/duplicate
rules, and returns only a complete verified ``tuple[LiveSample, ...]``.
"""

from __future__ import annotations

import hmac
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from factorix_core.contracts.replication_live import (
    DEFAULT_LIMITS,
    LIVE_SOURCE_KINDS,
    SESSION_LIMIT_FIELDS,
    ErrorCode,
    LiveProtocolError,
    LiveProtocolLimits,
    LiveSample,
    LiveSessionLimits,
    SnapshotBegin,
    SnapshotChunk,
    SnapshotEnd,
    SnapshotManifest,
    SnapshotScope,
    snapshot_chunk_hash,
    snapshot_content_hash,
)


def _fail(code: ErrorCode, message: str, field: str | None = None) -> LiveProtocolError:
    return LiveProtocolError(code, message, field_name=field)


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _require_now(now: datetime) -> datetime:
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise _fail(ErrorCode.INVALID_TIMESTAMP, "now must be a timezone-aware datetime.", "now")
    return now.astimezone(timezone.utc)


class LiveSnapshotStage:
    """One bounded snapshot staging validator; returns immutable samples on verified end."""

    def __init__(self, *, limits: LiveProtocolLimits = DEFAULT_LIMITS) -> None:
        if not isinstance(limits, LiveProtocolLimits) or not isinstance(limits.session, LiveSessionLimits):
            raise _fail(ErrorCode.INVALID_LIMITS, "Protocol limits are invalid.")
        for name in SESSION_LIMIT_FIELDS:
            value = getattr(limits.session, name)
            if type(value) is not int or value < 1:
                raise _fail(ErrorCode.INVALID_LIMITS, "Protocol limits must be positive integers.")
        self._limits = limits
        self._begin: SnapshotBegin | None = None
        self._expires_at: datetime | None = None
        self._chunks: dict[int, tuple[str, tuple[LiveSample, ...]]] = {}
        self._item_count = 0
        self._content_bytes = 0
        self._discard_reason: str | None = None

    @property
    def active(self) -> bool:
        return self._begin is not None

    @property
    def active_snapshot_id(self) -> str | None:
        return self._begin.snapshot_id if self._begin is not None else None

    @property
    def received_chunks(self) -> int:
        return len(self._chunks)

    @property
    def item_count(self) -> int:
        return self._item_count

    @property
    def discard_reason(self) -> str | None:
        return self._discard_reason

    def discard(self, reason: str = "DISCARDED") -> None:
        self._begin = None
        self._expires_at = None
        self._chunks.clear()
        self._item_count = 0
        self._content_bytes = 0
        self._discard_reason = reason

    def _fail_discard(self, code: ErrorCode, message: str, field: str | None = None) -> LiveProtocolError:
        self.discard(code.value)
        return _fail(code, message, field)

    def _require_active(self, now: datetime) -> tuple[datetime, SnapshotBegin]:
        moment = _require_now(now)
        if self._begin is None or self._expires_at is None:
            raise _fail(ErrorCode.SNAPSHOT_NOT_ACTIVE, "No active snapshot staging.", "snapshot_id")
        if moment >= self._expires_at:
            raise self._fail_discard(ErrorCode.SNAPSHOT_EXPIRED, "Snapshot staging has expired.", "now")
        return moment, self._begin

    def _check_identity_revision(self, begin: SnapshotBegin, message: SnapshotChunk | SnapshotEnd) -> None:
        if (
            message.session != begin.session
            or message.snapshot_id != begin.snapshot_id
            or message.generation != begin.generation
        ):
            raise self._fail_discard(ErrorCode.SNAPSHOT_MISMATCH, "Snapshot message does not match active begin.")
        if message.catalog_rev != begin.catalog_rev or message.policy_rev != begin.policy_rev:
            raise self._fail_discard(ErrorCode.REVISION_MISMATCH, "Snapshot revision changed mid-snapshot.")

    def begin(self, message: SnapshotBegin, *, now: datetime) -> None:
        moment = _require_now(now)
        if not isinstance(message, SnapshotBegin):
            raise _fail(ErrorCode.INVALID_FIELD, "begin requires a SnapshotBegin message.", "message")
        expected = message.expected_chunks
        if type(expected) is not int or expected < 0:
            raise _fail(ErrorCode.INVALID_FIELD, "expected_chunks must be non-negative.", "expected_chunks")
        if expected > self._limits.session.max_snapshot_chunks:
            raise _fail(ErrorCode.SNAPSHOT_LIMIT_EXCEEDED, "expected_chunks exceeds limit.", "expected_chunks")
        for name in ("catalog_rev", "policy_rev"):
            value = getattr(message, name)
            if type(value) is not int or value < 0:
                raise _fail(ErrorCode.INVALID_FIELD, f"{name} must be a non-negative integer.", name)
        for name in ("session", "snapshot_id", "generation"):
            value = getattr(message, name)
            if not isinstance(value, str) or not value:
                raise _fail(ErrorCode.INVALID_ID, f"{name} must be a non-empty string.", name)
        scope = message.scope
        if not isinstance(scope, SnapshotScope) or not scope.source_kinds:
            raise _fail(ErrorCode.INVALID_FIELD, "scope.source_kinds must be non-empty.", "scope")
        if any(kind not in LIVE_SOURCE_KINDS for kind in scope.source_kinds):
            raise _fail(ErrorCode.UNSUPPORTED_SOURCE_KIND, "Unsupported scope source_kind.", "scope.source_kinds")
        if not isinstance(message.checkpoint, dict) or not message.checkpoint:
            raise _fail(ErrorCode.INVALID_FIELD, "checkpoint must be a non-empty object.", "checkpoint")
        try:
            _canonical(message.checkpoint)
        except (TypeError, ValueError) as exc:
            raise _fail(ErrorCode.INVALID_FIELD, "checkpoint is not JSON-serializable.", "checkpoint") from exc
        self.discard("SNAPSHOT_REPLACED")
        self._begin = message
        self._expires_at = moment + timedelta(milliseconds=self._limits.session.snapshot_ttl_ms)
        self._discard_reason = None

    def chunk(self, message: SnapshotChunk, *, now: datetime) -> None:
        _moment, begin = self._require_active(now)
        if not isinstance(message, SnapshotChunk):
            raise self._fail_discard(ErrorCode.INVALID_FIELD, "chunk requires a SnapshotChunk message.", "message")
        self._check_identity_revision(begin, message)
        index = message.index
        if type(index) is not int or index < 0 or index >= begin.expected_chunks:
            raise self._fail_discard(
                ErrorCode.CHUNK_INDEX_OUT_OF_RANGE, "Snapshot chunk index is outside declared range.", "index"
            )
        try:
            items = tuple(message.items)
        except TypeError as exc:
            raise self._fail_discard(ErrorCode.INVALID_FIELD, "chunk items must be a sequence.", "items") from exc
        if any(not isinstance(item, LiveSample) for item in items):
            raise self._fail_discard(ErrorCode.INVALID_FIELD, "chunk items must be LiveSample values.", "items")
        if not isinstance(message.chunk_hash, str):
            raise self._fail_discard(ErrorCode.CHUNK_HASH_MISMATCH, "chunk_hash must be a digest.", "chunk_hash")
        chunk_hash = message.chunk_hash.strip().lower()
        if not hmac.compare_digest(snapshot_chunk_hash(index, items), chunk_hash):
            raise self._fail_discard(
                ErrorCode.CHUNK_HASH_MISMATCH, "Snapshot chunk hash does not match items.", "chunk_hash"
            )
        scope_kinds = set(begin.scope.source_kinds)
        if any(item.source_kind not in scope_kinds for item in items):
            raise self._fail_discard(
                ErrorCode.SNAPSHOT_SCOPE_MISMATCH, "Snapshot item is outside begin scope.", "items"
            )
        existing = self._chunks.get(index)
        if existing is not None:
            existing_hash, existing_items = existing
            if hmac.compare_digest(existing_hash, chunk_hash) and existing_items == items:
                return
            raise self._fail_discard(
                ErrorCode.CHUNK_HASH_CONFLICT, "Chunk index already staged with different content.", "index"
            )
        try:
            chunk_bytes = len(_canonical([item.to_dict() for item in items]).encode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise self._fail_discard(
                ErrorCode.INVALID_FIELD, "chunk items are not JSON-serializable.", "items"
            ) from exc
        if len(items) > self._limits.session.max_items_per_frame:
            raise self._fail_discard(ErrorCode.SNAPSHOT_LIMIT_EXCEEDED, "Chunk exceeds per-frame item limit.", "items")
        if chunk_bytes > self._limits.session.max_frame_bytes:
            raise self._fail_discard(ErrorCode.SNAPSHOT_LIMIT_EXCEEDED, "Chunk exceeds per-frame byte limit.", "items")
        if self._item_count + len(items) > self._limits.session.max_snapshot_items:
            raise self._fail_discard(ErrorCode.SNAPSHOT_LIMIT_EXCEEDED, "Snapshot item count exceeds limit.")
        if self._content_bytes + chunk_bytes > self._limits.session.max_snapshot_bytes:
            raise self._fail_discard(ErrorCode.SNAPSHOT_LIMIT_EXCEEDED, "Snapshot byte size exceeds limit.")
        self._chunks[index] = (chunk_hash, items)
        self._item_count += len(items)
        self._content_bytes += chunk_bytes

    def end(self, message: SnapshotEnd, *, now: datetime) -> tuple[LiveSample, ...]:
        _moment, begin = self._require_active(now)
        if not isinstance(message, SnapshotEnd):
            raise self._fail_discard(ErrorCode.INVALID_FIELD, "end requires a SnapshotEnd message.", "message")
        self._check_identity_revision(begin, message)
        if message.complete is not True:
            raise self._fail_discard(
                ErrorCode.SNAPSHOT_INCOMPLETE, "SNAPSHOT_END must confirm completeness.", "complete"
            )
        try:
            checkpoint_matches = _canonical(message.checkpoint) == _canonical(begin.checkpoint)
        except (TypeError, ValueError) as exc:
            raise self._fail_discard(ErrorCode.INVALID_FIELD, "checkpoint is not serializable.", "checkpoint") from exc
        if not checkpoint_matches:
            raise self._fail_discard(
                ErrorCode.MANIFEST_MISMATCH, "SNAPSHOT_END checkpoint differs from begin.", "checkpoint"
            )
        manifest = message.manifest
        if not isinstance(manifest, SnapshotManifest):
            raise self._fail_discard(ErrorCode.MANIFEST_MISMATCH, "manifest must be a SnapshotManifest.", "manifest")
        if type(manifest.total_items) is not int or type(manifest.chunk_count) is not int:
            raise self._fail_discard(ErrorCode.MANIFEST_MISMATCH, "manifest counts must be integers.", "manifest")
        if manifest.chunk_count != begin.expected_chunks:
            raise self._fail_discard(
                ErrorCode.MANIFEST_MISMATCH,
                "Manifest chunk_count differs from expected_chunks.",
                "manifest.chunk_count",
            )
        if set(self._chunks) != set(range(begin.expected_chunks)):
            raise self._fail_discard(ErrorCode.SNAPSHOT_INCOMPLETE, "Snapshot is missing declared chunks.")
        ordered_items = tuple(
            item for index in range(begin.expected_chunks) for item in self._chunks[index][1]
        )
        if len(ordered_items) != manifest.total_items:
            raise self._fail_discard(
                ErrorCode.MANIFEST_MISMATCH, "Manifest total_items differs from staged items.", "manifest.total_items"
            )
        counts = manifest.counts_by_kind
        if not isinstance(counts, dict) or any(type(value) is not int or value < 0 for value in counts.values()):
            raise self._fail_discard(
                ErrorCode.MANIFEST_MISMATCH, "Manifest counts_by_kind is invalid.", "manifest.counts_by_kind"
            )
        scope_kinds = set(begin.scope.source_kinds)
        if any(kind not in scope_kinds for kind in counts):
            raise self._fail_discard(
                ErrorCode.MANIFEST_MISMATCH, "Manifest counts_by_kind is outside scope.", "manifest.counts_by_kind"
            )
        if sum(counts.values()) != manifest.total_items:
            raise self._fail_discard(
                ErrorCode.MANIFEST_MISMATCH, "Manifest counts do not sum to total_items.", "manifest.counts_by_kind"
            )
        actual_counts = {kind: 0 for kind in scope_kinds}
        for item in ordered_items:
            if item.source_kind not in scope_kinds:
                raise self._fail_discard(ErrorCode.SNAPSHOT_SCOPE_MISMATCH, "Snapshot item is outside scope.")
            actual_counts[item.source_kind] += 1
        for kind, count in actual_counts.items():
            if counts.get(kind, 0) != count:
                raise self._fail_discard(
                    ErrorCode.MANIFEST_MISMATCH, "Manifest counts_by_kind differs from staged items.",
                    "manifest.counts_by_kind",
                )
        content_hash = manifest.content_hash
        if not isinstance(content_hash, str) or not hmac.compare_digest(
            snapshot_content_hash(ordered_items), content_hash.lower()
        ):
            raise self._fail_discard(
                ErrorCode.MANIFEST_MISMATCH, "Manifest content_hash differs from staged items.",
                "manifest.content_hash",
            )
        result = tuple(ordered_items)
        self.discard("COMPLETED")
        return result
