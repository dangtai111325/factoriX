"""Pure unit tests for bounded Center snapshot staging validation (W02 slice; no DB/socket)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from factorix.application.replication.live_snapshot import LiveSnapshotStage
from factorix_core.contracts.replication_live import (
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

NOW = datetime(2026, 12, 18, 3, 0, 10, tzinfo=timezone.utc)
TENANT_ID = "11111111-1111-4111-8111-111111111111"
ORIGIN_ID = "22222222-2222-4222-8222-222222222222"
SESSION = "session-example"
SNAPSHOT_ID = "snapshot-example"
GENERATION = "generation-0001"
SIGNAL_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SIGNAL_ID_2 = "aaaaaaaa-aaaa-4aaa-8aaa-bbbbbbbbbbbb"
MODEL_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _sample(
    source_id: str = SIGNAL_ID,
    *,
    source_kind: str = "signal",
    epoch: int = 4,
    seq: int | None = 6721,
    event_uid: str = "event-0001",
    value: object = 125.0,
) -> LiveSample:
    return LiveSample(
        source_kind=source_kind,
        source_id=source_id,
        source_epoch=epoch,
        sample_seq=seq,
        event_uid=event_uid,
        source_time=_dt("2026-12-18T03:00:05.000Z"),
        received_time=_dt("2026-12-18T03:00:05.080Z"),
        acquired_at=_dt("2026-12-18T03:00:05.120Z"),
        value=value,
        quality="GOOD",
    )


def _limits(*, session: dict[str, object] | None = None) -> LiveProtocolLimits:
    return LiveProtocolLimits(session=LiveSessionLimits(**(session or {})))


def _begin(
    *,
    expected_chunks: int = 2,
    snapshot_id: str = SNAPSHOT_ID,
    session: str = SESSION,
    generation: str = GENERATION,
    catalog_rev: int = 120,
    policy_rev: int = 9,
    source_kinds: tuple[str, ...] = ("signal", "model"),
) -> SnapshotBegin:
    return SnapshotBegin(
        session=session,
        snapshot_id=snapshot_id,
        generation=generation,
        catalog_rev=catalog_rev,
        policy_rev=policy_rev,
        scope=SnapshotScope(TENANT_ID, ORIGIN_ID, source_kinds),
        checkpoint={"cutoff_seq": 100},
        expected_chunks=expected_chunks,
    )


def _chunk(
    items: list[LiveSample],
    *,
    index: int = 0,
    snapshot_id: str = SNAPSHOT_ID,
    session: str = SESSION,
    generation: str = GENERATION,
    catalog_rev: int = 120,
    policy_rev: int = 9,
    chunk_hash: str | None = None,
) -> SnapshotChunk:
    return SnapshotChunk(
        session=session,
        snapshot_id=snapshot_id,
        generation=generation,
        catalog_rev=catalog_rev,
        policy_rev=policy_rev,
        index=index,
        chunk_hash=snapshot_chunk_hash(index, items) if chunk_hash is None else chunk_hash,
        items=tuple(items),
    )


def _manifest(
    items: list[LiveSample],
    *,
    chunk_count: int,
    **overrides: object,
) -> SnapshotManifest:
    counts = {"signal": 0, "model": 0}
    for item in items:
        counts[item.source_kind] += 1
    payload: dict[str, object] = {
        "total_items": len(items),
        "chunk_count": chunk_count,
        "content_hash": snapshot_content_hash(items),
        "counts_by_kind": counts,
    }
    payload.update(overrides)
    return SnapshotManifest(**payload)  # type: ignore[arg-type]


def _end(
    items: list[LiveSample],
    *,
    chunk_count: int,
    manifest: SnapshotManifest | None = None,
    complete: bool = True,
    checkpoint: dict[str, object] | None = None,
    session: str = SESSION,
    snapshot_id: str = SNAPSHOT_ID,
    generation: str = GENERATION,
    catalog_rev: int = 120,
    policy_rev: int = 9,
) -> SnapshotEnd:
    return SnapshotEnd(
        session=session,
        snapshot_id=snapshot_id,
        generation=generation,
        catalog_rev=catalog_rev,
        policy_rev=policy_rev,
        checkpoint={"cutoff_seq": 100} if checkpoint is None else checkpoint,
        complete=complete,
        manifest=_manifest(items, chunk_count=chunk_count) if manifest is None else manifest,
    )


def test_stage_happy_path_duplicate_chunk_and_immutable_tuple() -> None:
    stage = LiveSnapshotStage()
    first = _sample(SIGNAL_ID, seq=1)
    second = _sample(SIGNAL_ID_2, seq=2)
    model = _sample(MODEL_ID, source_kind="model", seq=3)
    ordered = [first, second, model]

    stage.begin(_begin(expected_chunks=2), now=NOW)
    assert stage.active and stage.active_snapshot_id == SNAPSHOT_ID
    stage.chunk(_chunk([first, second], index=0), now=NOW)
    stage.chunk(_chunk([first, second], index=0), now=NOW)  # identical duplicate is idempotent
    assert stage.received_chunks == 1 and stage.item_count == 2
    stage.chunk(_chunk([model], index=1), now=NOW)

    result = stage.end(_end(ordered, chunk_count=2), now=NOW)
    assert isinstance(result, tuple)
    assert result == (first, second, model)
    assert all(isinstance(item, LiveSample) for item in result)
    assert not stage.active
    assert stage.active_snapshot_id is None
    assert stage.received_chunks == 0 and stage.item_count == 0
    assert stage.discard_reason == "COMPLETED"


def test_empty_snapshot_returns_empty_tuple() -> None:
    stage = LiveSnapshotStage()
    stage.begin(_begin(expected_chunks=0, source_kinds=("signal",)), now=NOW)
    manifest = SnapshotManifest(
        total_items=0,
        chunk_count=0,
        content_hash=snapshot_content_hash([]),
        counts_by_kind={},
    )
    result = stage.end(_end([], chunk_count=0, manifest=manifest), now=NOW)
    assert result == ()
    assert not stage.active


def test_stage_ttl_boundary_and_invalid_clock() -> None:
    limits = _limits(session={"snapshot_ttl_ms": 1000})
    stage = LiveSnapshotStage(limits=limits)
    stage.begin(_begin(expected_chunks=1), now=NOW)
    stage.chunk(_chunk([_sample()], index=0), now=NOW + timedelta(milliseconds=999))
    with pytest.raises(LiveProtocolError) as exc:
        stage.end(_end([_sample()], chunk_count=1), now=NOW + timedelta(milliseconds=1000))
    assert exc.value.code == ErrorCode.SNAPSHOT_EXPIRED
    assert not stage.active and stage.discard_reason == "SNAPSHOT_EXPIRED"
    with pytest.raises(LiveProtocolError) as exc2:
        stage.chunk(_chunk([_sample()], index=0), now=NOW)
    assert exc2.value.code == ErrorCode.SNAPSHOT_NOT_ACTIVE

    stage2 = LiveSnapshotStage(limits=limits)
    with pytest.raises(LiveProtocolError) as exc3:
        stage2.begin(_begin(expected_chunks=1), now=NOW.replace(tzinfo=None))  # type: ignore[arg-type]
    assert exc3.value.code == ErrorCode.INVALID_TIMESTAMP


def test_stage_identity_and_revision_mismatch_discard() -> None:
    for overrides, expected in (
        ({"session": "other-session"}, ErrorCode.SNAPSHOT_MISMATCH),
        ({"snapshot_id": "other-snapshot"}, ErrorCode.SNAPSHOT_MISMATCH),
        ({"generation": "other-generation"}, ErrorCode.SNAPSHOT_MISMATCH),
        ({"catalog_rev": 121}, ErrorCode.REVISION_MISMATCH),
        ({"policy_rev": 10}, ErrorCode.REVISION_MISMATCH),
    ):
        stage = LiveSnapshotStage()
        stage.begin(_begin(expected_chunks=1), now=NOW)
        chunk = _chunk([_sample()], index=0, **overrides)
        with pytest.raises(LiveProtocolError) as exc:
            stage.chunk(chunk, now=NOW)
        assert exc.value.code == expected
        assert not stage.active

    stage = LiveSnapshotStage()
    stage.begin(_begin(expected_chunks=1), now=NOW)
    stage.chunk(_chunk([_sample()], index=0), now=NOW)
    end = _end([_sample()], chunk_count=1, generation="other-generation")
    with pytest.raises(LiveProtocolError) as end_exc:
        stage.end(end, now=NOW)
    assert end_exc.value.code == ErrorCode.SNAPSHOT_MISMATCH
    assert not stage.active


def test_stage_duplicate_conflict_index_hash_and_begin_bounds() -> None:
    stage = LiveSnapshotStage()
    stage.begin(_begin(expected_chunks=2), now=NOW)
    stage.chunk(_chunk([_sample()], index=0), now=NOW)
    with pytest.raises(LiveProtocolError) as conflict:
        stage.chunk(_chunk([_sample(value=999.0)], index=0), now=NOW)
    assert conflict.value.code == ErrorCode.CHUNK_HASH_CONFLICT
    assert not stage.active

    for index in (2, -1):
        stage = LiveSnapshotStage()
        stage.begin(_begin(expected_chunks=2), now=NOW)
        with pytest.raises(LiveProtocolError) as range_exc:
            stage.chunk(_chunk([_sample()], index=index), now=NOW)
        assert range_exc.value.code == ErrorCode.CHUNK_INDEX_OUT_OF_RANGE
        assert not stage.active

    stage = LiveSnapshotStage()
    stage.begin(_begin(expected_chunks=1), now=NOW)
    with pytest.raises(LiveProtocolError) as hash_exc:
        stage.chunk(_chunk([_sample()], index=0, chunk_hash="0" * 64), now=NOW)
    assert hash_exc.value.code == ErrorCode.CHUNK_HASH_MISMATCH
    assert not stage.active

    with pytest.raises(LiveProtocolError) as begin_exc:
        LiveSnapshotStage().begin(
            _begin(expected_chunks=LiveSessionLimits().max_snapshot_chunks + 1), now=NOW
        )
    assert begin_exc.value.code == ErrorCode.SNAPSHOT_LIMIT_EXCEEDED


def test_stage_incomplete_snapshot_never_publishes_partial_tuple() -> None:
    stage = LiveSnapshotStage()
    stage.begin(_begin(expected_chunks=2), now=NOW)
    stage.chunk(_chunk([_sample()], index=0), now=NOW)
    with pytest.raises(LiveProtocolError) as exc:
        stage.end(_end([_sample()], chunk_count=2), now=NOW)
    assert exc.value.code == ErrorCode.SNAPSHOT_INCOMPLETE
    assert not stage.active

    stage2 = LiveSnapshotStage()
    stage2.begin(_begin(expected_chunks=1), now=NOW)
    stage2.chunk(_chunk([_sample()], index=0), now=NOW)
    with pytest.raises(LiveProtocolError) as exc2:
        stage2.end(_end([_sample()], chunk_count=1, complete=False), now=NOW)
    assert exc2.value.code == ErrorCode.SNAPSHOT_INCOMPLETE
    assert not stage2.active


def test_stage_manifest_checkpoint_scope_and_hash_checks() -> None:
    item = _sample()
    base_manifest = _manifest([item], chunk_count=1)
    bad_manifests = [
        _manifest([item], chunk_count=1, total_items=2, counts_by_kind={"signal": 2, "model": 0}),
        _manifest([item], chunk_count=2),
        _manifest([item], chunk_count=1, content_hash="f" * 64),
        _manifest([item], chunk_count=1, counts_by_kind={"signal": 0, "model": 1}),
        _manifest([item], chunk_count=1, counts_by_kind={"signal": 1, "model": 0, "edge": 0}),
    ]
    for manifest in bad_manifests:
        stage = LiveSnapshotStage()
        stage.begin(_begin(expected_chunks=1), now=NOW)
        stage.chunk(_chunk([item], index=0), now=NOW)
        with pytest.raises(LiveProtocolError) as exc:
            stage.end(_end([item], chunk_count=1, manifest=manifest), now=NOW)
        assert exc.value.code == ErrorCode.MANIFEST_MISMATCH
        assert not stage.active

    stage = LiveSnapshotStage()
    stage.begin(_begin(expected_chunks=1), now=NOW)
    stage.chunk(_chunk([item], index=0), now=NOW)
    with pytest.raises(LiveProtocolError) as checkpoint_exc:
        stage.end(_end([item], chunk_count=1, manifest=base_manifest, checkpoint={"cutoff_seq": 101}), now=NOW)
    assert checkpoint_exc.value.code == ErrorCode.MANIFEST_MISMATCH
    assert not stage.active

    scoped_stage = LiveSnapshotStage()
    scoped_stage.begin(_begin(expected_chunks=1, source_kinds=("signal",)), now=NOW)
    model = _sample(MODEL_ID, source_kind="model", seq=2)
    with pytest.raises(LiveProtocolError) as scope_exc:
        scoped_stage.chunk(_chunk([model], index=0), now=NOW)
    assert scope_exc.value.code == ErrorCode.SNAPSHOT_SCOPE_MISMATCH
    assert not scoped_stage.active


def test_stage_limits_begin_replacement_and_explicit_discard() -> None:
    small_items = _limits(session={"max_snapshot_items": 1})
    stage = LiveSnapshotStage(limits=small_items)
    stage.begin(_begin(expected_chunks=1), now=NOW)
    with pytest.raises(LiveProtocolError) as exc:
        stage.chunk(_chunk([_sample(seq=1), _sample(SIGNAL_ID_2, seq=2)], index=0), now=NOW)
    assert exc.value.code == ErrorCode.SNAPSHOT_LIMIT_EXCEEDED
    assert not stage.active

    small_frame = _limits(session={"max_items_per_frame": 1})
    stage_frame = LiveSnapshotStage(limits=small_frame)
    stage_frame.begin(_begin(expected_chunks=1), now=NOW)
    with pytest.raises(LiveProtocolError) as frame_exc:
        stage_frame.chunk(_chunk([_sample(seq=1), _sample(SIGNAL_ID_2, seq=2)], index=0), now=NOW)
    assert frame_exc.value.code == ErrorCode.SNAPSHOT_LIMIT_EXCEEDED
    assert not stage_frame.active

    small_bytes = _limits(session={"max_snapshot_bytes": 10})
    stage_bytes = LiveSnapshotStage(limits=small_bytes)
    stage_bytes.begin(_begin(expected_chunks=1), now=NOW)
    with pytest.raises(LiveProtocolError) as bytes_exc:
        stage_bytes.chunk(_chunk([_sample()], index=0), now=NOW)
    assert bytes_exc.value.code == ErrorCode.SNAPSHOT_LIMIT_EXCEEDED
    assert not stage_bytes.active

    stage_replace = LiveSnapshotStage()
    stage_replace.begin(_begin(expected_chunks=2, snapshot_id="snap-1"), now=NOW)
    stage_replace.chunk(_chunk([_sample()], index=0, snapshot_id="snap-1"), now=NOW)
    stage_replace.begin(_begin(expected_chunks=1, snapshot_id="snap-2"), now=NOW)
    assert stage_replace.active_snapshot_id == "snap-2"
    assert stage_replace.received_chunks == 0 and stage_replace.item_count == 0
    stage_replace.discard("AUTH_REVOKED")
    assert not stage_replace.active and stage_replace.discard_reason == "AUTH_REVOKED"
    with pytest.raises(LiveProtocolError) as discard_exc:
        stage_replace.chunk(_chunk([_sample()], index=0, snapshot_id="snap-2"), now=NOW)
    assert discard_exc.value.code == ErrorCode.SNAPSHOT_NOT_ACTIVE
