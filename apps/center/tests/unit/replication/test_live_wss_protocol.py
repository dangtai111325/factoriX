"""Pure codec/bounds unit tests for the machine Live WSS protocol contract (W02 slice).

Defensive parsing and authoritative ordering-evidence checks only. No database, network, TLS,
auth, or session-tracking state machine is exercised here.
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from typing import Any, get_args

import pytest

from factorix_core.contracts.replication_live import (
    AckKind,
    Accept,
    Credit,
    Delta,
    ErrorCode,
    Hello,
    LiveAck,
    LiveMessage,
    LiveMessageType,
    LiveOrderEvidence,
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
    decode_live_message,
    encode_live_message,
    is_newer_sample,
    live_ordering_key,
    sample_ordering_key,
    snapshot_chunk_hash,
    snapshot_content_hash,
)

TENANT_ID = "11111111-1111-4111-8111-111111111111"
ORIGIN_ID = "22222222-2222-4222-8222-222222222222"
SESSION = "session-example"
SNAPSHOT_ID = "snapshot-example"
GENERATION = "generation-0001"
SIGNAL_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SIGNAL_ID_2 = "aaaaaaaa-aaaa-4aaa-8aaa-bbbbbbbbbbbb"
MODEL_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _wire(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"))


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _sample(
    source_id: str = SIGNAL_ID,
    *,
    source_kind: str = "signal",
    epoch: int = 4,
    seq: int | None = 6721,
    event_uid: str = "event-0001",
    source_time: str | None = "2026-12-18T03:00:05.000Z",
    received_time: str = "2026-12-18T03:00:05.080Z",
    acquired_at: str = "2026-12-18T03:00:05.120Z",
    value: Any = 125.0,
    quality: str = "GOOD",
    field_path: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "source_kind": source_kind,
        "source_id": source_id,
        "source_epoch": epoch,
        "sample_seq": seq,
        "event_uid": event_uid,
        "source_time": source_time,
        "received_time": received_time,
        "acquired_at": acquired_at,
        "value": value,
        "quality": quality,
    }
    if field_path is not None:
        payload["field_path"] = field_path
    return payload


def _sample_live(
    source_id: str = SIGNAL_ID,
    *,
    source_kind: str = "signal",
    epoch: int = 4,
    seq: int | None = 6721,
    event_uid: str = "event-0001",
    source_time: str | None = "2026-12-18T03:00:05.000Z",
    received_time: str = "2026-12-18T03:00:05.080Z",
    acquired_at: str = "2026-12-18T03:00:05.120Z",
    value: Any = 125.0,
    quality: str = "GOOD",
    field_path: str | None = None,
) -> LiveSample:
    return LiveSample(
        source_kind=source_kind,
        source_id=source_id,
        source_epoch=epoch,
        sample_seq=seq,
        event_uid=event_uid,
        source_time=_dt(source_time) if source_time is not None else None,
        received_time=_dt(received_time),
        acquired_at=_dt(acquired_at),
        value=value,
        quality=quality,
        field_path=field_path,
    )


def _limits(*, session: dict[str, Any] | None = None, **overrides: Any) -> LiveProtocolLimits:
    return LiveProtocolLimits(session=LiveSessionLimits(**(session or {})), **overrides)


def _scope_dict() -> dict[str, Any]:
    return {
        "tenant_id": TENANT_ID,
        "origin_installation_id": ORIGIN_ID,
        "source_kinds": ["signal", "model"],
        "resource_ids": [SIGNAL_ID],
    }


def _hello_dict(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "type": "HELLO",
        "catalog_rev": 120,
        "policy_rev": 9,
        "capabilities": ["live.v1", "snapshot.v1"],
    }
    payload.update(overrides)
    return payload


def _accept_dict(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "type": "ACCEPT",
        "session": SESSION,
        "catalog_rev": 120,
        "policy_rev": 9,
        "capabilities": ["live.v1", "snapshot.v1"],
        "limits": LiveSessionLimits().to_dict(),
    }
    payload.update(overrides)
    return payload


def _delta_dict(
    *,
    session: str = SESSION,
    frame_seq: int = 1,
    items: list[dict[str, Any]] | None = None,
    msg_type: str = "DELTA",
) -> dict[str, Any]:
    return {
        "version": 1,
        "type": msg_type,
        "session": session,
        "frame_seq": frame_seq,
        "catalog_rev": 120,
        "policy_rev": 9,
        "items": [_sample()] if items is None else items,
    }


def _begin_dict(
    *,
    snapshot_id: str = SNAPSHOT_ID,
    expected_chunks: int = 2,
) -> dict[str, Any]:
    return {
        "version": 1,
        "type": "SNAPSHOT_BEGIN",
        "session": SESSION,
        "snapshot_id": snapshot_id,
        "generation": GENERATION,
        "catalog_rev": 120,
        "policy_rev": 9,
        "scope": _scope_dict(),
        "checkpoint": {"cutoff_seq": 100},
        "expected_chunks": expected_chunks,
    }


def _chunk_dict(
    *,
    index: int = 0,
    items: list[dict[str, Any]] | None = None,
    chunk_hash: str | None = None,
) -> dict[str, Any]:
    chunk_items = [_sample()] if items is None else items
    computed = snapshot_chunk_hash(index, [_sample_from_dict(item) for item in chunk_items])
    return {
        "version": 1,
        "type": "SNAPSHOT_CHUNK",
        "session": SESSION,
        "snapshot_id": SNAPSHOT_ID,
        "generation": GENERATION,
        "catalog_rev": 120,
        "policy_rev": 9,
        "index": index,
        "chunk_hash": computed if chunk_hash is None else chunk_hash,
        "items": chunk_items,
    }


def _manifest_dict(items: list[dict[str, Any]], *, chunk_count: int) -> dict[str, Any]:
    counts = {"signal": 0, "model": 0}
    for item in items:
        counts[item["source_kind"]] += 1
    return {
        "total_items": len(items),
        "chunk_count": chunk_count,
        "content_hash": snapshot_content_hash([_sample_from_dict(item) for item in items]),
        "counts_by_kind": counts,
    }


def _end_dict(*, manifest: dict[str, Any] | None = None, complete: bool = True) -> dict[str, Any]:
    return {
        "version": 1,
        "type": "SNAPSHOT_END",
        "session": SESSION,
        "snapshot_id": SNAPSHOT_ID,
        "generation": GENERATION,
        "catalog_rev": 120,
        "policy_rev": 9,
        "checkpoint": {"cutoff_seq": 100},
        "complete": complete,
        "manifest": {
            "total_items": 1,
            "chunk_count": 2,
            "content_hash": snapshot_content_hash([_sample_live()]),
            "counts_by_kind": {"signal": 1, "model": 0},
        }
        if manifest is None
        else manifest,
    }


def _sample_from_dict(item: dict[str, Any]) -> LiveSample:
    return LiveSample(
        source_kind=item["source_kind"],
        source_id=item["source_id"],
        source_epoch=item["source_epoch"],
        sample_seq=item.get("sample_seq"),
        event_uid=item.get("event_uid", ""),
        source_time=_dt(item["source_time"]) if item.get("source_time") is not None else None,
        received_time=_dt(item["received_time"]),
        acquired_at=_dt(item["acquired_at"]),
        value=item["value"],
        quality=item["quality"],
        field_path=item.get("field_path"),
    )


def _decoded(payload: dict[str, Any], *, limits: LiveProtocolLimits | None = None) -> Any:
    return decode_live_message(_wire(payload), limits=limits)


# --------------------------------------------------------------------------- codec round-trips and P0 §8 shapes


def test_p0_initial_bounds_and_defaults() -> None:
    limits = LiveSessionLimits()
    assert limits.max_frame_bytes == 256 * 1024
    assert limits.max_items_per_frame == 250
    assert limits.max_in_flight_frames == 2
    assert limits.max_credit_items == 250
    assert limits.max_credit_bytes == 256 * 1024
    assert limits.snapshot_ttl_ms == 60_000
    assert limits.max_snapshot_chunks == 200
    assert LiveProtocolLimits().session == limits


def test_all_p0_message_types_round_trip() -> None:
    sample = _sample_live()
    chunk_items = (_sample_live(),)
    chunk_hash = snapshot_chunk_hash(0, chunk_items)
    manifest = SnapshotManifest(
        total_items=1,
        chunk_count=1,
        content_hash=snapshot_content_hash(chunk_items),
        counts_by_kind={"signal": 1},
    )
    messages = [
        Hello(catalog_rev=120, policy_rev=9, capabilities=("live.v1", "snapshot.v1")),
        Accept(
            session=SESSION,
            catalog_rev=120,
            policy_rev=9,
            capabilities=("live.v1",),
            limits=LiveSessionLimits(),
        ),
        SnapshotBegin(
            session=SESSION,
            snapshot_id=SNAPSHOT_ID,
            generation=GENERATION,
            catalog_rev=120,
            policy_rev=9,
            scope=SnapshotScope(TENANT_ID, ORIGIN_ID, ("signal", "model")),
            checkpoint={"cutoff_seq": 100},
            expected_chunks=1,
        ),
        SnapshotChunk(
            session=SESSION,
            snapshot_id=SNAPSHOT_ID,
            generation=GENERATION,
            catalog_rev=120,
            policy_rev=9,
            index=0,
            chunk_hash=chunk_hash,
            items=chunk_items,
        ),
        SnapshotEnd(
            session=SESSION,
            snapshot_id=SNAPSHOT_ID,
            generation=GENERATION,
            catalog_rev=120,
            policy_rev=9,
            checkpoint={"cutoff_seq": 100},
            complete=True,
            manifest=manifest,
        ),
        Delta(session=SESSION, frame_seq=1, catalog_rev=120, policy_rev=9, items=(sample,)),
        Observed(session=SESSION, frame_seq=1, catalog_rev=120, policy_rev=9, items=(sample,)),
        LiveAck(session=SESSION, frame_seq=1, ack_kind=AckKind.APPLIED.value, credit_items=2, credit_bytes=1024),
        Credit(session=SESSION, credit_items=0, credit_bytes=0),
        ResyncRequired(session=SESSION, reason="POLICY_CHANGED", scope={"source_kinds": ["signal"]}),
        Ping(session=SESSION, nonce="n-1"),
        Pong(),
    ]
    for message in messages:
        encoded = encode_live_message(message)
        decoded = decode_live_message(encoded)
        assert decoded == message
        assert encode_live_message(decoded) == encoded
    assert {item.value for item in LiveMessageType} == {
        "HELLO",
        "ACCEPT",
        "SNAPSHOT_BEGIN",
        "SNAPSHOT_CHUNK",
        "SNAPSHOT_END",
        "DELTA",
        "OBSERVED",
        "LIVE_ACK",
        "CREDIT",
        "RESYNC_REQUIRED",
        "PING",
        "PONG",
    }


def test_p0_delta_fields_and_distinct_utc_timestamps_preserved() -> None:
    payload = _delta_dict(frame_seq=43)
    message = _decoded(payload)
    assert isinstance(message, Delta)
    (sample,) = message.items
    assert sample.source_kind == "signal"
    assert sample.source_id == SIGNAL_ID
    assert sample.source_epoch == 4
    assert sample.sample_seq == 6721
    assert sample.event_uid == "event-0001"
    assert sample.source_time == _dt("2026-12-18T03:00:05.000Z")
    assert sample.received_time == _dt("2026-12-18T03:00:05.080Z")
    assert sample.acquired_at == _dt("2026-12-18T03:00:05.120Z")
    assert sample.received_time != sample.acquired_at
    assert sample.value == 125.0
    assert sample.quality == "GOOD"

    missing_received = _sample()
    missing_received.pop("received_time")
    with pytest.raises(LiveProtocolError) as exc:
        _decoded(_delta_dict(items=[missing_received]))
    assert exc.value.code == ErrorCode.MISSING_FIELD

    missing_event = _sample()
    missing_event.pop("event_uid")
    with pytest.raises(LiveProtocolError) as exc2:
        _decoded(_delta_dict(items=[missing_event]))
    assert exc2.value.code == ErrorCode.MISSING_FIELD

    # Existing latest_state source_sequence is nullable; codec keeps None and orders as -1.
    null_seq = _decoded(_delta_dict(items=[_sample(seq=None)]))
    assert null_seq.items[0].sample_seq is None
    assert sample_ordering_key(null_seq.items[0])[2] == -1


# --------------------------------------------------------------------------- authoritative ordering evidence


def test_order_evidence_tuple_matches_latest_state_comparator() -> None:
    sample = _sample_live(
        epoch=7,
        seq=42,
        event_uid="evt-42",
        received_time="2026-12-18T03:00:05.080Z",
        acquired_at="2026-12-18T03:00:06.999Z",
    )
    evidence = sample.order_evidence
    assert evidence == LiveOrderEvidence(
        epoch=7,
        received_time=_dt("2026-12-18T03:00:05.080Z"),
        source_sequence=42,
        event_uid="evt-42",
    )
    expected = (
        7,
        _dt("2026-12-18T03:00:05.080Z"),
        42,
        "evt-42",
    )
    assert live_ordering_key(evidence) == expected
    assert sample_ordering_key(sample) == expected

    base = LiveOrderEvidence(1, _dt("2026-12-18T03:00:05.080Z"), 10, "a")
    newer_epoch = LiveOrderEvidence(2, _dt("2026-12-18T02:00:00.000Z"), -1, "")
    newer_received = LiveOrderEvidence(1, _dt("2026-12-18T03:00:05.081Z"), -1, "")
    same_received_high_seq = LiveOrderEvidence(1, _dt("2026-12-18T03:00:05.080Z"), 11, "")
    same_received_seq_uid = LiveOrderEvidence(1, _dt("2026-12-18T03:00:05.080Z"), 10, "b")
    older_received_high_seq = LiveOrderEvidence(1, _dt("2026-12-18T03:00:05.079Z"), 9999, "z")
    assert live_ordering_key(newer_epoch) > live_ordering_key(base)
    assert live_ordering_key(newer_received) > live_ordering_key(base)
    assert live_ordering_key(same_received_high_seq) > live_ordering_key(base)
    assert live_ordering_key(same_received_seq_uid) > live_ordering_key(base)
    assert live_ordering_key(older_received_high_seq) < live_ordering_key(base)
    # None source_sequence maps to -1 and None received_time sorts at minimum, matching _order_key.
    assert live_ordering_key(LiveOrderEvidence(1, None, None, "")) == (
        1,
        datetime.min.replace(tzinfo=timezone.utc),
        -1,
        "",
    )


def test_ordering_uses_received_time_not_acquired_at_and_frame_seq_is_separate() -> None:
    # acquired_at/source_time change but ordering evidence (received_time/seq/event_uid) is unchanged.
    early_received_later_acquired = _sample_live(
        seq=10,
        event_uid="evt-10",
        received_time="2026-12-18T03:00:05.000Z",
        acquired_at="2026-12-18T03:00:09.000Z",
    )
    later_received = _sample_live(
        seq=1,
        event_uid="evt-01",
        received_time="2026-12-18T03:00:05.001Z",
        acquired_at="2026-12-18T03:00:05.002Z",
    )
    assert sample_ordering_key(early_received_later_acquired) == (
        4,
        _dt("2026-12-18T03:00:05.000Z"),
        10,
        "evt-10",
    )
    assert is_newer_sample(later_received, early_received_later_acquired)
    assert not is_newer_sample(early_received_later_acquired, later_received)

    same_received = _sample_live(
        seq=10,
        event_uid="evt-10",
        received_time="2026-12-18T03:00:05.000Z",
        acquired_at="2026-12-18T03:00:05.999Z",
    )
    assert sample_ordering_key(same_received) == sample_ordering_key(early_received_later_acquired)
    assert not is_newer_sample(same_received, early_received_later_acquired)
    assert not is_newer_sample(early_received_later_acquired, same_received)

    # frame_seq lives on the data frame and is independent of sample ordering.
    frame_one = _decoded(_delta_dict(frame_seq=1, items=[_sample(seq=10, event_uid="e10")]))
    frame_two = _decoded(_delta_dict(frame_seq=2, items=[_sample(seq=1, event_uid="e1")]))
    assert frame_one.frame_seq == 1 and frame_two.frame_seq == 2
    assert sample_ordering_key(frame_one.items[0]) == sample_ordering_key(frame_one.items[0])
    assert sample_ordering_key(frame_two.items[0]) < sample_ordering_key(frame_one.items[0])
    # Older frame numbers can be accepted later as separate sessions; no state machine is kept here.
    assert not hasattr(frame_one.items[0], "frame_seq")


# --------------------------------------------------------------------------- defensive parsing and bounds (B09)


@pytest.mark.parametrize("raw", ["", "   ", "[]", "123", "null", '"text"', "{bad json"])
def test_malformed_frames_rejected(raw: str) -> None:
    with pytest.raises(LiveProtocolError) as exc:
        decode_live_message(raw)
    assert exc.value.code == ErrorCode.INVALID_JSON


def test_frame_type_utf8_duplicate_keys_and_non_finite_rejected() -> None:
    with pytest.raises(LiveProtocolError) as exc:
        decode_live_message(1234)  # type: ignore[arg-type]
    assert exc.value.code == ErrorCode.INVALID_FRAME_TYPE

    with pytest.raises(LiveProtocolError) as exc2:
        decode_live_message(b'{"version":1,"type":"PING","nonce":"\xff"}')
    assert exc2.value.code == ErrorCode.INVALID_UTF8

    with pytest.raises(LiveProtocolError) as exc3:
        decode_live_message('{"version":1,"type":"PING","version":1}')
    assert exc3.value.code == ErrorCode.DUPLICATE_JSON_KEY

    for value_text in ("NaN", "Infinity", "-Infinity", "1e999"):
        raw = _wire(_delta_dict()).replace('"value":125.0', f'"value":{value_text}')
        with pytest.raises(LiveProtocolError) as exc4:
            decode_live_message(raw)
        assert exc4.value.code == ErrorCode.NON_FINITE_NUMBER


def test_depth_and_frame_byte_bounds() -> None:
    deep: Any = 0
    for _ in range(17):
        deep = [deep]
    with pytest.raises(LiveProtocolError) as exc:
        decode_live_message(_wire(_delta_dict(items=[_sample(value=deep)])))
    assert exc.value.code == ErrorCode.PAYLOAD_TOO_DEEP

    raw = '{"version":1,"type":"PING","payload":' + "[" * 25 + "0" + "]" * 25 + "}"
    with pytest.raises(LiveProtocolError) as exc2:
        decode_live_message(raw)
    assert exc2.value.code == ErrorCode.PAYLOAD_TOO_DEEP

    encoded = encode_live_message(Ping())
    exact = _limits(session={"max_frame_bytes": len(encoded)})
    assert decode_live_message(encoded, limits=exact) == Ping()
    with pytest.raises(LiveProtocolError) as exc3:
        decode_live_message(encoded, limits=_limits(session={"max_frame_bytes": len(encoded) - 1}))
    assert exc3.value.code == ErrorCode.FRAME_TOO_LARGE

    utf8_payload = _delta_dict(items=[_sample(value="ééé")])
    raw_utf8 = json.dumps(utf8_payload, separators=(",", ":"), ensure_ascii=False)
    raw_len = len(raw_utf8.encode("utf-8"))
    assert raw_len > len(raw_utf8)
    with pytest.raises(LiveProtocolError) as exc4:
        decode_live_message(raw_utf8, limits=_limits(session={"max_frame_bytes": raw_len - 1}))
    assert exc4.value.code == ErrorCode.FRAME_TOO_LARGE

    with pytest.raises(LiveProtocolError) as exc5:
        encode_live_message(Ping(), limits=_limits(session={"max_frame_bytes": len(encoded) - 1}))
    assert exc5.value.code == ErrorCode.FRAME_TOO_LARGE


def test_protocol_version_message_type_unknown_fields_and_json_auth_rejection() -> None:
    for bad_version, expected in [
        (2, ErrorCode.UNSUPPORTED_PROTOCOL_VERSION),
        (0, ErrorCode.UNSUPPORTED_PROTOCOL_VERSION),
        ("1", ErrorCode.INVALID_FIELD),
        (True, ErrorCode.INVALID_FIELD),
    ]:
        with pytest.raises(LiveProtocolError) as exc:
            _decoded(_hello_dict(version=bad_version))
        assert exc.value.code == expected

    missing = _hello_dict()
    missing.pop("version")
    with pytest.raises(LiveProtocolError) as exc2:
        _decoded(missing)
    assert exc2.value.code == ErrorCode.MISSING_FIELD

    for bad_type, expected in [
        ("delta", ErrorCode.UNKNOWN_MESSAGE_TYPE),
        ("UNKNOWN", ErrorCode.UNKNOWN_MESSAGE_TYPE),
        (1, ErrorCode.INVALID_FIELD),
    ]:
        with pytest.raises(LiveProtocolError) as exc3:
            _decoded(_hello_dict(type=bad_type))
        assert exc3.value.code == expected

    for field in ("token", "authorization", "peer_id", "tenant_id"):
        with pytest.raises(LiveProtocolError) as exc4:
            _decoded(_hello_dict(**{field: "self-declared"}))
        assert exc4.value.code == ErrorCode.UNKNOWN_FIELD

    delta_extra = _delta_dict()
    delta_extra["authorization"] = "Bearer nope"
    with pytest.raises(LiveProtocolError) as exc5:
        _decoded(delta_extra)
    assert exc5.value.code == ErrorCode.UNKNOWN_FIELD

    item_extra = _delta_dict(items=[{**_sample(), "extra": 1}])
    with pytest.raises(LiveProtocolError) as exc6:
        _decoded(item_extra)
    assert exc6.value.code == ErrorCode.UNKNOWN_FIELD

    for extra in ({"source_time": "2026-12-18T03:00:05.000Z"}, {"value": 1.0}, {"timestamp": 1}):
        with pytest.raises(LiveProtocolError) as exc7:
            _decoded({"version": 1, "type": "PING", **extra})
        assert exc7.value.code == ErrorCode.UNKNOWN_FIELD


def test_item_count_and_json_value_bounds() -> None:
    items = [_sample(SIGNAL_ID, seq=1), _sample(SIGNAL_ID_2, seq=1)]
    limits = _limits(session={"max_items_per_frame": 2})
    assert isinstance(_decoded(_delta_dict(items=items), limits=limits), Delta)
    with pytest.raises(LiveProtocolError) as exc:
        _decoded(
            _delta_dict(items=items + [_sample(MODEL_ID, source_kind="model", seq=1)]),
            limits=limits,
        )
    assert exc.value.code == ErrorCode.ITEMS_LIMIT_EXCEEDED

    with pytest.raises(LiveProtocolError) as exc2:
        _decoded(_delta_dict(items=[_sample(value="x" * 8193)]))
    assert exc2.value.code == ErrorCode.STRING_TOO_LONG

    with pytest.raises(LiveProtocolError) as exc3:
        _decoded(_delta_dict(items=[_sample(value=[0] * 513)]))
    assert exc3.value.code == ErrorCode.PAYLOAD_TOO_WIDE

    with pytest.raises(LiveProtocolError) as exc4:
        _decoded(_delta_dict(items=[_sample(value={f"k{i}": i for i in range(257)})]))
    assert exc4.value.code == ErrorCode.PAYLOAD_TOO_WIDE

    with pytest.raises(LiveProtocolError) as exc5:
        _decoded(_delta_dict(items=[_sample(value=2**63)]))
    assert exc5.value.code == ErrorCode.VALUE_OUT_OF_RANGE

    with pytest.raises(LiveProtocolError) as exc6:
        _decoded(_delta_dict(items=[_sample(seq=True)]))
    assert exc6.value.code == ErrorCode.INVALID_FIELD


def test_sample_ids_kinds_quality_epoch_seq_and_event_uid_validation() -> None:
    for bad_id in ("bad id", "bad\nid", "x" * 129, ""):
        with pytest.raises(LiveProtocolError) as exc:
            _decoded(_delta_dict(items=[_sample(bad_id)]))
        assert exc.value.code == ErrorCode.INVALID_ID

    with pytest.raises(LiveProtocolError) as exc2:
        _decoded(_delta_dict(items=[_sample(source_kind="resource")]))
    assert exc2.value.code == ErrorCode.UNSUPPORTED_SOURCE_KIND

    for bad_quality in ("STALE", "UNKNOWN", "good"):
        with pytest.raises(LiveProtocolError) as exc3:
            _decoded(_delta_dict(items=[_sample(quality=bad_quality)]))
        assert exc3.value.code == ErrorCode.INVALID_QUALITY

    with pytest.raises(LiveProtocolError) as exc4:
        _decoded(_delta_dict(items=[_sample(epoch=0)]))
    assert exc4.value.code == ErrorCode.VALUE_OUT_OF_RANGE

    with pytest.raises(LiveProtocolError) as exc5:
        _decoded(_delta_dict(items=[_sample(seq=-1)]))
    assert exc5.value.code == ErrorCode.VALUE_OUT_OF_RANGE

    with pytest.raises(LiveProtocolError) as exc6:
        _decoded(_delta_dict(frame_seq=0))
    assert exc6.value.code == ErrorCode.VALUE_OUT_OF_RANGE

    for bad_uid in ("", "bad\nuid", "u" * 257):
        with pytest.raises(LiveProtocolError) as exc7:
            _decoded(_delta_dict(items=[_sample(event_uid=bad_uid)]))
        assert exc7.value.code == ErrorCode.INVALID_ID

    with pytest.raises(LiveProtocolError) as exc8:
        _decoded(_delta_dict(items=[_sample(field_path="bad\npath")]))
    assert exc8.value.code == ErrorCode.INVALID_ID


def test_timestamp_syntax_timezone_and_no_arbitrary_clock_check() -> None:
    # Valid UTC offset and far-future/normal timestamps parse; wall-clock checks belong to runtime.
    sample = _sample(
        received_time="2099-01-01T00:00:00.000Z",
        acquired_at="2026-12-18T10:00:05.120+07:00",
        source_time=None,
    )
    decoded = _decoded(_delta_dict(items=[sample]))
    assert isinstance(decoded, Delta)
    assert decoded.items[0].received_time == _dt("2099-01-01T00:00:00.000Z")
    assert decoded.items[0].acquired_at == _dt("2026-12-18T03:00:05.120Z")
    assert decoded.items[0].source_time is None

    for bad in (
        "2026-12-18T03:00:05",
        "2026-12-18 03:00:05Z",
        "not-a-timestamp",
        "2026-12-18T03:00:05.080+99:00",
    ):
        with pytest.raises(LiveProtocolError) as exc:
            _decoded(_delta_dict(items=[_sample(received_time=bad)]))
        assert exc.value.code == ErrorCode.INVALID_TIMESTAMP

    with pytest.raises(LiveProtocolError) as exc2:
        _decoded(_delta_dict(items=[_sample(acquired_at="2026-12-18T03:00:05")]))
    assert exc2.value.code == ErrorCode.INVALID_TIMESTAMP


def test_snapshot_chunk_hash_manifest_and_accept_limits_bounds() -> None:
    with pytest.raises(LiveProtocolError) as exc:
        _decoded(_chunk_dict(chunk_hash="0" * 64))
    assert exc.value.code == ErrorCode.CHUNK_HASH_MISMATCH

    tampered = _chunk_dict()
    tampered["items"][0]["value"] = 999.0
    with pytest.raises(LiveProtocolError) as exc2:
        _decoded(tampered)
    assert exc2.value.code == ErrorCode.CHUNK_HASH_MISMATCH

    with pytest.raises(LiveProtocolError) as exc3:
        _decoded(_chunk_dict(chunk_hash="not-a-digest"))
    assert exc3.value.code == ErrorCode.CHUNK_HASH_MISMATCH

    manifest = _manifest_dict([_sample()], chunk_count=1)
    assert isinstance(_decoded(_end_dict(manifest=manifest)), SnapshotEnd)
    bad_sum = {**manifest, "counts_by_kind": {"signal": 0, "model": 0}}
    with pytest.raises(LiveProtocolError) as exc4:
        _decoded(_end_dict(manifest=bad_sum))
    assert exc4.value.code == ErrorCode.MANIFEST_MISMATCH

    too_large = LiveSessionLimits().to_dict()
    too_large["max_frame_bytes"] = LiveSessionLimits().max_frame_bytes + 1
    with pytest.raises(LiveProtocolError) as exc5:
        _decoded(_accept_dict(limits=too_large))
    assert exc5.value.code == ErrorCode.LIMITS_EXCEEDED
    assert isinstance(_decoded(_accept_dict()), Accept)

    over_credit = {
        "version": 1,
        "type": "LIVE_ACK",
        "session": SESSION,
        "frame_seq": 1,
        "ack_kind": AckKind.APPLIED.value,
        "credit_items": LiveSessionLimits().max_credit_items + 1,
        "credit_bytes": 1,
    }
    with pytest.raises(LiveProtocolError) as exc6:
        _decoded(over_credit)
    assert exc6.value.code == ErrorCode.VALUE_OUT_OF_RANGE


def test_snapshot_begin_scope_and_resync_scope_bounds() -> None:
    begin = _decoded(_begin_dict(expected_chunks=2))
    assert isinstance(begin, SnapshotBegin)
    assert begin.scope.tenant_id == TENANT_ID
    assert begin.expected_chunks == 2

    for overrides in (
        {"scope": {**_scope_dict(), "source_kinds": []}},
        {"scope": {**_scope_dict(), "source_kinds": ["resource"]}},
        {"scope": {**_scope_dict(), "unknown": True}},
        {"expected_chunks": LiveSessionLimits().max_snapshot_chunks + 1},
        {"checkpoint": {}},
    ):
        with pytest.raises(LiveProtocolError) as exc:
            _decoded({**_begin_dict(), **overrides})
        assert exc.value.code in {
            ErrorCode.INVALID_FIELD,
            ErrorCode.UNSUPPORTED_SOURCE_KIND,
            ErrorCode.UNKNOWN_FIELD,
            ErrorCode.VALUE_OUT_OF_RANGE,
        }

    resync = _decoded(
        {
            "version": 1,
            "type": "RESYNC_REQUIRED",
            "session": SESSION,
            "reason": "POLICY_CHANGED",
            "scope": {"source_kinds": ["signal"], "frame_seq": 2},
        }
    )
    assert isinstance(resync, ResyncRequired)
    with pytest.raises(LiveProtocolError) as exc2:
        _decoded(
            {
                "version": 1,
                "type": "RESYNC_REQUIRED",
                "session": SESSION,
                "reason": "POLICY_CHANGED",
                "scope": {},
            }
        )
    assert exc2.value.code == ErrorCode.INVALID_FIELD


# --------------------------------------------------------------------------- SnapshotAck discriminated LIVE_ACK


def _snapshot_ack_dict(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "type": "LIVE_ACK",
        "session": SESSION,
        "snapshot_id": SNAPSHOT_ID,
        "generation": GENERATION,
        "ack_kind": AckKind.APPLIED.value,
        "credit_items": 250,
        "credit_bytes": 256 * 1024,
    }
    payload.update(overrides)
    return payload


def test_snapshot_ack_strict_union_roundtrip_and_immutability() -> None:
    ack = SnapshotAck(
        session=SESSION,
        snapshot_id=SNAPSHOT_ID,
        generation=GENERATION,
        credit_items=12,
        credit_bytes=4096,
    )
    assert ack.ack_kind == AckKind.APPLIED.value
    encoded = encode_live_message(ack)
    decoded = decode_live_message(encoded)
    assert isinstance(decoded, SnapshotAck)
    assert not isinstance(decoded, LiveAck)
    assert decoded == ack
    assert encode_live_message(decoded) == encoded
    wire = json.loads(encoded)
    assert set(wire) == {
        "version", "type", "session", "snapshot_id", "generation",
        "ack_kind", "credit_items", "credit_bytes",
    }
    assert wire["type"] == "LIVE_ACK"
    assert wire["ack_kind"] == "APPLIED"
    assert "frame_seq" not in wire

    with pytest.raises(FrozenInstanceError):
        ack.session = "other-session"  # type: ignore[misc]

    frame_ack = decode_live_message(
        _wire({
            "version": 1,
            "type": "LIVE_ACK",
            "session": SESSION,
            "frame_seq": 7,
            "ack_kind": AckKind.APPLIED.value,
            "credit_items": 1,
            "credit_bytes": 64,
        })
    )
    assert isinstance(frame_ack, LiveAck)
    assert not isinstance(frame_ack, SnapshotAck)
    assert "snapshot_id" not in json.loads(encode_live_message(frame_ack))

    union_args = get_args(LiveMessage)
    assert SnapshotAck in union_args and LiveAck in union_args


def test_snapshot_ack_strict_wire_errors_and_credit_bounds() -> None:
    valid = decode_live_message(_wire(_snapshot_ack_dict()))
    assert isinstance(valid, SnapshotAck)
    assert valid.ack_kind == AckKind.APPLIED.value

    for bad_kind in ("STAGED", "DUPLICATE", "REJECTED", "applied", 1):
        with pytest.raises(LiveProtocolError) as kind_exc:
            decode_live_message(_wire(_snapshot_ack_dict(ack_kind=bad_kind)))
        assert kind_exc.value.code == ErrorCode.INVALID_FIELD

    missing_kind = _snapshot_ack_dict()
    missing_kind.pop("ack_kind")
    with pytest.raises(LiveProtocolError) as miss_kind_exc:
        decode_live_message(_wire(missing_kind))
    assert miss_kind_exc.value.code == ErrorCode.MISSING_FIELD

    for field in ("snapshot_id", "generation"):
        missing = _snapshot_ack_dict()
        missing.pop(field)
        with pytest.raises(LiveProtocolError) as missing_exc:
            decode_live_message(_wire(missing))
        assert missing_exc.value.code == ErrorCode.MISSING_FIELD

    with pytest.raises(LiveProtocolError) as mixed_exc:
        decode_live_message(_wire(_snapshot_ack_dict(frame_seq=3)))
    assert mixed_exc.value.code == ErrorCode.INVALID_FIELD

    frame_with_snapshot = {
        "version": 1,
        "type": "LIVE_ACK",
        "session": SESSION,
        "frame_seq": 3,
        "snapshot_id": SNAPSHOT_ID,
        "ack_kind": AckKind.APPLIED.value,
        "credit_items": 1,
        "credit_bytes": 64,
    }
    with pytest.raises(LiveProtocolError) as frame_mix_exc:
        decode_live_message(_wire(frame_with_snapshot))
    assert frame_mix_exc.value.code == ErrorCode.INVALID_FIELD

    for bad_credits in (
        {"credit_items": -1},
        {"credit_bytes": -1},
        {"credit_items": LiveSessionLimits().max_credit_items + 1},
        {"credit_bytes": LiveSessionLimits().max_credit_bytes + 1},
    ):
        with pytest.raises(LiveProtocolError) as credit_exc:
            decode_live_message(_wire(_snapshot_ack_dict(**bad_credits)))
        assert credit_exc.value.code == ErrorCode.VALUE_OUT_OF_RANGE

    for bad_type in ({"credit_items": True}, {"credit_bytes": 1.0}):
        with pytest.raises(LiveProtocolError) as type_exc:
            decode_live_message(_wire(_snapshot_ack_dict(**bad_type)))
        assert type_exc.value.code == ErrorCode.INVALID_FIELD

    for field in ("session", "snapshot_id", "generation"):
        with pytest.raises(LiveProtocolError) as id_exc:
            decode_live_message(_wire(_snapshot_ack_dict(**{field: "bad id"})))
        assert id_exc.value.code == ErrorCode.INVALID_ID

    with pytest.raises(LiveProtocolError) as direct_exc:
        SnapshotAck(
            session=SESSION,
            snapshot_id=SNAPSHOT_ID,
            generation=GENERATION,
            credit_items=1,
            credit_bytes=64,
            ack_kind="STAGED",  # type: ignore[arg-type]
        )
    assert direct_exc.value.code == ErrorCode.INVALID_FIELD
