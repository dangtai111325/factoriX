"""Focused unit tests for the bounded Edge Live WSS sender (W03)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest

from factorix.application.replication import live_sender as LS
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import (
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
    decode_live_message,
    encode_live_message,
    sample_ordering_key,
    snapshot_chunk_hash,
    snapshot_content_hash,
)

TENANT_ID = "11111111-1111-4111-8111-111111111111"
ORIGIN_ID = "22222222-2222-4222-8222-222222222222"
PEER_ID = "33333333-3333-4333-8333-333333333333"
RESOURCE_ID = "44444444-4444-4444-8444-444444444444"
RESOURCE_ID_2 = "44444444-4444-4444-8444-bbbbbbbbbbbb"
SIGNAL_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SIGNAL_ID_2 = "aaaaaaaa-aaaa-4aaa-8aaa-bbbbbbbbbbbb"
MODEL_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
OBS_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
SESSION = "session-fixture"
GENERATION = "generation-0001"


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


def _context(**overrides: Any) -> LS.EdgeLiveContext:
    defaults: dict[str, Any] = dict(
        peer_trust_id=PEER_ID,
        tenant_id=TENANT_ID,
        origin_installation_id=ORIGIN_ID,
        endpoint="https://center:8443",
        tls_fingerprint="a" * 64,
        token="edge-secret-token",
        export_scope={"mode": "ALL"},
        policy={"revision": 9, "default_mode": "LATEST", "rules_json": []},
        ancestors={RESOURCE_ID: (), RESOURCE_ID_2: ()},
        signal_resources={SIGNAL_ID: RESOURCE_ID, SIGNAL_ID_2: RESOURCE_ID_2},
        model_resources={MODEL_ID: RESOURCE_ID},
        catalog_rev=120,
        policy_rev=9,
        active_epoch=4,
        generation=GENERATION,
        scope_resource_ids=(),
    )
    defaults.update(overrides)
    return LS.EdgeLiveContext(**defaults)


def _snapshot_ack_raw(
    session: str = SESSION,
    snapshot_id: str = "snap-1",
    generation: str = GENERATION,
    *,
    ack_kind: str = "APPLIED",
    credit_items: int = 250,
    credit_bytes: int = 256 * 1024,
    extra: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "version": 1,
        "type": "LIVE_ACK",
        "session": session,
        "snapshot_id": snapshot_id,
        "generation": generation,
        "ack_kind": ack_kind,
        "credit_items": credit_items,
        "credit_bytes": credit_bytes,
    }
    if extra:
        payload.update(extra)
    return json.dumps(payload, separators=(",", ":"))


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.closed = False
        self.on_send: Any = None

    async def send(self, data: bytes) -> None:
        self.sent.append(data)
        if self.on_send is not None:
            await self.on_send(self, data)

    async def recv(self) -> Any:
        item = await self.incoming.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self) -> None:
        self.closed = True


class ScriptedCenter:
    """Minimal in-memory Center peer for protocol-flow tests."""

    def __init__(
        self,
        *,
        session: str = SESSION,
        limits: LiveSessionLimits | None = None,
        accept_capabilities: tuple[str, ...] = ("live-v1",),
        accept_catalog_rev: int = 120,
        accept_policy_rev: int = 9,
        snapshot_credits: tuple[int, int] = (250, 256 * 1024),
        snapshot_ack_hook: Any = None,
        data_ack_hook: Any = None,
    ) -> None:
        self.session = session
        self.limits = limits or LiveSessionLimits()
        self.accept_capabilities = accept_capabilities
        self.accept_catalog_rev = accept_catalog_rev
        self.accept_policy_rev = accept_policy_rev
        self.snapshot_credits = snapshot_credits
        self.snapshot_ack_hook = snapshot_ack_hook
        self.data_ack_hook = data_ack_hook
        self.frames: list[Any] = []
        self.ws = FakeWS()
        self.ws.on_send = self._on_send

    async def _on_send(self, ws: FakeWS, payload: bytes) -> None:
        message = decode_live_message(payload)
        self.frames.append(message)
        if isinstance(message, Hello):
            ws.incoming.put_nowait(
                encode_live_message(
                    Accept(
                        session=self.session,
                        catalog_rev=self.accept_catalog_rev,
                        policy_rev=self.accept_policy_rev,
                        capabilities=self.accept_capabilities,
                        limits=self.limits,
                    )
                )
            )
        elif isinstance(message, SnapshotEnd):
            if self.snapshot_ack_hook is not None:
                raw = self.snapshot_ack_hook(message)
                if raw is not None:
                    ws.incoming.put_nowait(raw)
            else:
                ws.incoming.put_nowait(
                    _snapshot_ack_raw(
                        session=self.session,
                        snapshot_id=message.snapshot_id,
                        generation=message.generation,
                        credit_items=self.snapshot_credits[0],
                        credit_bytes=self.snapshot_credits[1],
                    )
                )
        elif isinstance(message, (Delta, Observed)):
            if self.data_ack_hook is not None:
                raw = self.data_ack_hook(message)
                if raw is not None:
                    ws.incoming.put_nowait(raw)
            else:
                ws.incoming.put_nowait(
                    encode_live_message(
                        LiveAck(
                            session=self.session,
                            frame_seq=message.frame_seq,
                            ack_kind=AckKind.APPLIED.value,
                            credit_items=self.limits.max_credit_items,
                            credit_bytes=self.limits.max_credit_bytes,
                        )
                    )
                )


class _FakeBind:
    class dialect:
        name = "postgresql"


class _FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)


class FakeSession:
    def __init__(self, responses: dict[str, list[dict[str, Any]]]) -> None:
        self.responses = responses
        self.statements: list[str] = []
        self.rolled_back = False

    def get_bind(self) -> _FakeBind:
        return _FakeBind()

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        sql = str(statement)
        self.statements.append(sql)
        if "SET TRANSACTION" in sql:
            return _FakeResult([])
        for marker, rows in self.responses.items():
            if marker in sql:
                return _FakeResult(rows)
        return _FakeResult([])

    async def rollback(self) -> None:
        self.rolled_back = True

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class FakeFactory:
    def __init__(self, responses: dict[str, list[dict[str, Any]]]) -> None:
        self.responses = responses
        self.sessions: list[FakeSession] = []

    def __call__(self) -> FakeSession:
        session = FakeSession(self.responses)
        self.sessions.append(session)
        return session


def _callbacks(ctx: LS.EdgeLiveContext | None = None, **overrides: Any) -> LS.LiveSenderCallbacks:
    snapshot = overrides.pop("samples", [_sample()])
    context_box = {"ctx": ctx if ctx is not None else _context()}

    async def load_context() -> LS.EdgeLiveContext | None:
        return context_box["ctx"]

    async def read_snapshot(context: LS.EdgeLiveContext, limits: LiveSessionLimits) -> list[LiveSample]:
        return list(snapshot)

    callbacks = LS.LiveSenderCallbacks(
        load_context=load_context,
        read_snapshot=read_snapshot,
        **overrides,
    )
    callbacks.context_box = context_box  # type: ignore[attr-defined]
    callbacks.samples = snapshot  # type: ignore[attr-defined]
    return callbacks


def _config(**overrides: Any) -> LS.LiveSenderConfig:
    defaults: dict[str, Any] = dict(
        flush_interval_ms=10,
        scope_revalidate_s=10.0,
        reconcile_interval_s=10.0,
        handshake_timeout_s=1.0,
        snapshot_ack_timeout_s=1.0,
        ack_timeout_s=1.0,
        heartbeat_interval_s=10.0,
        idle_wait_s=0.001,
        min_backoff_s=0.001,
        max_backoff_s=0.005,
    )
    defaults.update(overrides)
    return LS.LiveSenderConfig(**defaults)


# --------------------------------------------------------------------------- row mapping


def test_signal_row_mapping_real_timestamps_sequence_and_uid_fallbacks() -> None:
    row = {
        "signal_id": SIGNAL_ID,
        "resource_id": RESOURCE_ID,
        "observation_id": OBS_ID,
        "event_uid": "evt-42",
        "value_json": {"v": 125.0},
        "quality": "GOOD",
        "received_time": _dt("2026-12-18T03:00:05.080Z"),
        "last_acquired_at": _dt("2026-12-18T03:00:06.999Z"),
        "source_time": _dt("2026-12-18T03:00:05.000Z"),
        "data_epoch": 7,
        "source_sequence": 42,
    }
    sample = LS.signal_row_to_live_sample(row)
    assert sample.source_kind == "signal"
    assert sample.source_epoch == 7
    assert sample.sample_seq == 42
    assert sample.event_uid == "evt-42"
    assert sample.received_time == _dt("2026-12-18T03:00:05.080Z")
    assert sample.acquired_at == _dt("2026-12-18T03:00:06.999Z")
    assert sample.received_time != sample.acquired_at
    assert sample.source_time == _dt("2026-12-18T03:00:05.000Z")
    assert sample.value == 125.0
    # Round-trip through the 3849627 codec keeps distinct timestamps and ordering tuple.
    wire = encode_live_message(Delta(session=SESSION, frame_seq=1, catalog_rev=120, policy_rev=9, items=(sample,)))
    decoded = decode_live_message(wire)
    assert decoded.items[0] == sample
    assert sample_ordering_key(decoded.items[0]) == (7, _dt("2026-12-18T03:00:05.080Z"), 42, "evt-42")

    # Missing event_uid falls back to authoritative observation_id (same SQL comparator fallback).
    fallback = LS.signal_row_to_live_sample({**row, "event_uid": None})
    assert fallback.event_uid == OBS_ID
    fallback_empty = LS.signal_row_to_live_sample({**row, "event_uid": "", "observation_id": OBS_ID})
    assert fallback_empty.event_uid == OBS_ID
    # No synthetic deterministic UID: missing both authoritative IDs fails closed.
    with pytest.raises(LS.LiveSenderError) as missing_uid:
        LS.signal_row_to_live_sample({**row, "event_uid": "", "observation_id": None})
    assert missing_uid.value.code == "MISSING_EVENT_UID"
    # Missing last_acquired_at uses received_time (real timestamp), not wall clock.
    no_acquired = LS.signal_row_to_live_sample({**row, "last_acquired_at": None})
    assert no_acquired.acquired_at == no_acquired.received_time
    # Null sequence remains None and orders as -1; unknown quality never becomes GOOD.
    null_seq = LS.signal_row_to_live_sample(
        {**row, "source_sequence": None, "quality": "STALE", "value_json": '{"v": 0}'}
    )
    assert null_seq.sample_seq is None
    assert null_seq.quality == "UNCERTAIN"
    assert null_seq.value == 0
    assert sample_ordering_key(null_seq)[2] == -1
    with pytest.raises(LS.LiveSenderError) as missing_ts:
        LS.signal_row_to_live_sample({**row, "received_time": None})
    assert missing_ts.value.code == "INVALID_TIMESTAMP"


def test_model_row_mapping_filters_denied_fields_and_uses_real_timestamps() -> None:
    ctx = _context(export_scope={"mode": "ALL", "denied_field_paths": ["secret"]})
    row = {
        "group_id": MODEL_ID,
        "resource_id": RESOURCE_ID,
        "body_text": json.dumps({"public": 1, "secret": 2}),
        "sampled_at": _dt("2026-12-18T03:00:05.000Z"),
        "updated_at": _dt("2026-12-18T03:00:05.080Z"),
        "error_count": 0,
    }
    sample = LS.model_row_to_live_sample(row, context=ctx, active_epoch=4)
    assert sample is not None
    assert sample.source_kind == "model"
    assert sample.source_epoch == 4
    assert sample.sample_seq is None
    assert sample.value == {"public": 1}
    assert sample.received_time == _dt("2026-12-18T03:00:05.080Z")
    assert sample.acquired_at == _dt("2026-12-18T03:00:05.000Z")
    assert sample.received_time != sample.acquired_at
    sampled_at = _dt("2026-12-18T03:00:05.000Z")
    assert sample.event_uid == hashlib.sha256(
        f"model:{MODEL_ID}:4:{sampled_at.isoformat()}".encode("utf-8")
    ).hexdigest()

    # Committed row timestamps only: update fallback is committed sampled_at, never wall-clock now.
    no_updated = LS.model_row_to_live_sample({**row, "updated_at": None}, context=ctx, active_epoch=4)
    assert no_updated is not None
    assert no_updated.acquired_at == sampled_at
    assert no_updated.received_time == sampled_at
    with pytest.raises(LS.LiveSenderError) as missing_sampled_at:
        LS.model_row_to_live_sample({**row, "sampled_at": None}, context=ctx, active_epoch=4)
    assert missing_sampled_at.value.code == "INVALID_TIMESTAMP"

    hidden_all = LS.model_row_to_live_sample(
        {**row, "body_text": json.dumps({"secret": 2})}, context=ctx, active_epoch=4
    )
    assert hidden_all is None
    denied_resource = LS.model_row_to_live_sample(
        row,
        context=_context(export_scope={"mode": "SELECTED", "resource_ids": [RESOURCE_ID_2]}),
        active_epoch=4,
    )
    assert denied_resource is None


# --------------------------------------------------------------------------- dirty coalescing


def test_dirty_buffer_coalesces_old_versions_bounds_and_conflicts() -> None:
    buf = LS.BoundedDirtyBuffer(max_keys=2)
    s1 = _sample(value=1.0, seq=1, event_uid="e1", received_time="2026-12-18T03:00:05.000Z")
    s2 = _sample(value=2.0, seq=2, event_uid="e2", received_time="2026-12-18T03:00:05.500Z")
    s2_conflict = _sample(value=99.0, seq=2, event_uid="e2", received_time="2026-12-18T03:00:05.500Z")
    assert buf.mark(s1) is True
    assert buf.mark(s2) is True
    assert len(buf) == 1
    assert buf.entries()[0].sample == s2
    # Older replay never overwrites newer.
    assert buf.mark(s1) is False
    assert buf.entries()[0].sample == s2
    # Exact duplicate version/content is ignored; same version different content conflicts.
    assert buf.mark(s2) is False
    with pytest.raises(LS.LiveVersionConflict):
        buf.mark(s2_conflict)
    # Bounded cardinality: third key overflows instead of growing forever.
    s3 = _sample(SIGNAL_ID_2, value=3.0, seq=1, event_uid="e3")
    assert buf.mark(s3) is True
    s4 = _sample(
        "aaaaaaaa-aaaa-4aaa-8aaa-cccccccccccc",
        value=4.0,
        seq=1,
        event_uid="e4",
    )
    assert buf.mark(s4) is False
    assert buf.overflow is True
    assert len(buf) == 2
    # ACK of older sent version must not drop a newer dirty version; matching version clears.
    newer = _sample(value=5.0, seq=3, event_uid="e3", received_time="2026-12-18T03:00:06.000Z")
    buf.mark(newer)
    buf.ack_applied({LS.DirtyKey.from_sample(newer): sample_ordering_key(s2)})
    assert len(buf) == 2
    buf.ack_applied({LS.DirtyKey.from_sample(newer): sample_ordering_key(newer)})
    assert len(buf) == 1
    # Snapshot coverage drops equal/older dirty but keeps newer.
    covered = _sample(
        signal_id := SIGNAL_ID_2,
        value=3.0,
        seq=1,
        event_uid="e3",
        received_time="2026-12-18T03:00:05.080Z",
    )
    buf.mark(_sample(signal_id, value=6.0, seq=9, event_uid="e9", received_time="2026-12-18T03:00:09.000Z"))
    assert buf.drop_covered([covered]) == 0
    # Fairness: least-recently-sent (never sent) entries come first.
    buf2 = LS.BoundedDirtyBuffer(max_keys=4)
    a = _sample(SIGNAL_ID, value=1.0, seq=1, event_uid="a")
    b = _sample(SIGNAL_ID_2, value=1.0, seq=1, event_uid="b")
    buf2.mark(a)
    buf2.mark(b)
    assert [e.key.source_id for e in buf2.entries()] == [SIGNAL_ID, SIGNAL_ID_2]
    buf2.mark_sent([LS.DirtyKey.from_sample(a)])
    assert [e.key.source_id for e in buf2.entries()] == [SIGNAL_ID_2, SIGNAL_ID]


# --------------------------------------------------------------------------- PG snapshot read


@pytest.mark.asyncio
async def test_pg_committed_snapshot_is_read_only_consistent_and_scoped() -> None:
    ctx = _context(
        export_scope={"mode": "ALL", "denied_signal_ids": [SIGNAL_ID_2], "denied_field_paths": ["secret"]},
        ancestors={RESOURCE_ID: (), RESOURCE_ID_2: ()},
        signal_resources={SIGNAL_ID: RESOURCE_ID, SIGNAL_ID_2: RESOURCE_ID_2},
        model_resources={MODEL_ID: RESOURCE_ID},
        active_epoch=4,
    )
    signal_rows = [
        {
            "signal_id": SIGNAL_ID,
            "resource_id": RESOURCE_ID,
            "observation_id": OBS_ID,
            "event_uid": None,
            "value_json": {"v": 125.0},
            "quality": "GOOD",
            "received_time": _dt("2026-12-18T03:00:05.080Z"),
            "last_acquired_at": _dt("2026-12-18T03:00:05.120Z"),
            "source_time": _dt("2026-12-18T03:00:05.000Z"),
            "data_epoch": 4,
            "source_sequence": 6721,
        },
        {
            "signal_id": SIGNAL_ID_2,
            "resource_id": RESOURCE_ID_2,
            "observation_id": OBS_ID,
            "event_uid": "evt-2",
            "value_json": {"v": 2.0},
            "quality": "GOOD",
            "received_time": _dt("2026-12-18T03:00:05.080Z"),
            "last_acquired_at": _dt("2026-12-18T03:00:05.120Z"),
            "source_time": None,
            "data_epoch": 4,
            "source_sequence": 1,
        },
    ]
    model_rows = [
        {
            "group_id": MODEL_ID,
            "resource_id": RESOURCE_ID,
            "body_text": json.dumps({"public": 1, "secret": 2}),
            "sampled_at": _dt("2026-12-18T03:00:05.000Z"),
            "updated_at": _dt("2026-12-18T03:00:05.080Z"),
            "error_count": 0,
        }
    ]
    factory = FakeFactory(
        {
            "telemetry_generations": [{"active_epoch": 4}],
            "FROM latest_signal_state": signal_rows,
            "FROM model_state": model_rows,
        }
    )
    samples = await LS.read_pg_committed_snapshot(factory, context=ctx, limits=LiveSessionLimits())
    assert [s.source_id for s in samples] == [MODEL_ID, SIGNAL_ID]
    model, signal = samples
    assert model.value == {"public": 1}
    assert model.received_time != model.acquired_at
    # Keyed reads apply the same signal denials and model field filtering
    # when the session-wide source maps are absent.
    pending = replace(ctx, signal_resources={}, model_resources={})
    keys = [LS.DirtyKey("signal", sid) for sid in (SIGNAL_ID, SIGNAL_ID_2)]
    keys.append(LS.DirtyKey("model", MODEL_ID))
    assert await LS.read_pg_latest_for_keys(factory, context=pending, keys=keys) == [signal, model]
    assert signal.event_uid == OBS_ID
    assert signal.received_time != signal.acquired_at

    session = factory.sessions[0]
    assert session.statements[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert all(
        stmt.lstrip().startswith("SELECT") or stmt.startswith("SET TRANSACTION") for stmt in session.statements
    )
    assert not any(
        keyword in stmt.upper()
        for stmt in session.statements
        for keyword in ("INSERT ", "UPDATE ", "DELETE ")
    )
    assert session.rolled_back is True


@pytest.mark.asyncio
async def test_load_edge_live_context_reads_scope_policy_without_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(LS, "decrypt_secret", lambda data_key, token: "decrypted-token")
    factory = FakeFactory(
        {
            "installation_profile": [{"installation_id": ORIGIN_ID, "role": "EDGE"}],
            "FROM peer_trust": [
                {
                    "id": PEER_ID,
                    "tenant_id": TENANT_ID,
                    "peer_installation_id": "99999999-9999-4999-8999-999999999999",
                    "peer_tenant_id": TENANT_ID,
                    "peer_endpoint": "https://center:8443",
                    "peer_tls_fingerprint": "f" * 64,
                    "encrypted_token": b"encrypted",
                    "scopes_json": ["replication"],
                    "export_scope_json": {"mode": "SELECTED", "resource_ids": [RESOURCE_ID]},
                    "sync_paused": False,
                    "state": "ACTIVE",
                    "revoked_at": None,
                    "expires_at": None,
                }
            ],
            "FROM sync_policies": [
                {
                    "revision": 12,
                    "default_mode": "LATEST",
                    "rules_json": [{"selector_kind": "signal", "selector_id": SIGNAL_ID, "mode": "LOCAL_ONLY"}],
                    "origin_installation_id": ORIGIN_ID,
                }
            ],
            "FROM resources": [{"id": RESOURCE_ID, "parent_id": None}],
            "FROM signal_definitions": [{"id": SIGNAL_ID, "resource_id": RESOURCE_ID}],
            "FROM output_groups": [{"id": MODEL_ID, "resource_id": RESOURCE_ID}],
            "replica_catalog_revision": [{"current_revision": 15}],
            "telemetry_generations": [{"active_epoch": 4}],
        }
    )
    ctx = await LS.read_pg_live_context(factory)
    session = factory.sessions[0]
    assert ctx is not None
    assert ctx.token == "decrypted-token"
    assert ctx.catalog_rev == 15
    assert ctx.policy_rev == 12
    assert ctx.active_epoch == 4
    assert ctx.generation == "gen-15-12"
    assert ctx.scope_resource_ids == (RESOURCE_ID,)
    assert ctx.signal_resources == {SIGNAL_ID: RESOURCE_ID}
    assert ctx.model_resources == {MODEL_ID: RESOURCE_ID}
    assert ctx.ancestors == {RESOURCE_ID: ()}
    assert session.statements[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert all(stmt.lstrip().upper().startswith("SELECT") for stmt in session.statements[1:])

    # Dirty reads get the resource from the selected row. They still require
    # the same current trust, scope, ancestors, policy and telemetry epoch.
    pending = await LS.read_pg_live_context(factory, include_source_maps=False)
    assert pending == replace(ctx, signal_resources={}, model_resources={})
    statements = factory.sessions[-1].statements
    assert statements == [
        sql for sql in session.statements if "FROM signal_definitions" not in sql and "FROM output_groups" not in sql
    ]
    row = dict(
        signal_id=SIGNAL_ID, resource_id=RESOURCE_ID, event_uid="denied", quality="GOOD",
        value_json={"v": 1}, received_time=_dt("2026-12-18T03:00:05Z"), data_epoch=4,
    )
    factory.responses["FROM latest_signal_state"] = [
        row, dict(row, signal_id=SIGNAL_ID_2, event_uid="allowed"),
    ]
    keys = [LS.DirtyKey("signal", sid) for sid in (SIGNAL_ID, SIGNAL_ID_2)]
    full = await LS.read_pg_latest_for_keys(factory, context=ctx, keys=keys)
    assert [sample.event_uid for sample in full] == ["allowed"]
    assert await LS.read_pg_latest_for_keys(factory, context=pending, keys=keys) == full


def test_live_read_schedule_banks_only_one_unused_interval() -> None:
    from factorix.transport.background.live_worker import _next_read_deadline

    # After idle, a second wave need not wait behind the first. A third
    # requires a new slot. Even a long delay never banks an unlimited burst.
    due = 0.0
    starts = []
    for arrival in (100, 100.05, 100.06, 100.10, 400, 400, 400):
        start = max(due, arrival)
        starts.append(start)
        due = _next_read_deadline(due, start, 0.25)
    assert starts == [100, 100.05, 100.25, 100.50, 400, 400, 400.25]


def test_live_read_schedule_bounds_sustained_work() -> None:
    from factorix.transport.background.live_worker import _next_read_deadline

    due = 0.0
    for index in range(1000):
        start = max(due, 10.0)
        assert start == 10.0 + max(0, index - 1) * 0.25
        due = _next_read_deadline(due, start, 0.25)

# --------------------------------------------------------------------------- snapshot checkpoint


def _pack_context(samples: list[LiveSample]) -> LS.EdgeLiveContext:
    return _context(signal_resources={s.source_id: RESOURCE_ID for s in samples}, model_resources={})


def _pack_snapshot(samples: list[LiveSample], **overrides: int) -> list[SnapshotChunk]:
    ctx = _pack_context(samples)
    limits = LiveSessionLimits(**overrides)
    checkpoint = LS.build_snapshot_checkpoint(
        context=ctx, samples=samples, catalog_rev=ctx.catalog_rev, policy_rev=ctx.policy_rev, dirty_seq=0
    )
    _, chunks, _ = LS._build_snapshot_messages(
        session=SESSION, snapshot_id="snapshot-pack", generation=GENERATION,
        catalog_rev=ctx.catalog_rev, policy_rev=ctx.policy_rev, scope=LS._scope_for(ctx, limits),
        checkpoint=checkpoint, samples=samples, limits=LiveProtocolLimits(session=limits),
    )
    return chunks


def _pack_state() -> LS._SessionState:
    limits = LiveSessionLimits()
    return LS._SessionState(
        session=SESSION, catalog_rev=120, policy_rev=9, generation=GENERATION,
        limits=LiveProtocolLimits(session=limits), credits_items=limits.max_credit_items,
        credits_bytes=limits.max_credit_bytes,
    )


@pytest.mark.parametrize("frame_type", [Delta, Observed])
def test_utf8_frame_respects_exact_wire_credit_without_dropping_pending(frame_type) -> None:
    samples = [_sample(value='Đo "nhiệt"\n'), _sample(SIGNAL_ID_2, value="液位")]
    ctx = _pack_context(samples)
    sender = LS.EdgeLiveSender(_callbacks(ctx))
    state = _pack_state()
    state.frame_seq = 99
    for sample in samples:
        sender.mark_dirty(sample)
        if frame_type is Observed:
            state.last_confirmed[LS.DirtyKey.from_sample(sample)] = _sample(sample.source_id, seq=1, value=sample.value)
    expected = frame_type(SESSION, 100, 120, 9, tuple(samples))
    encoded = encode_live_message(expected)
    state.credits_bytes = 1
    assert sender._build_next_data_frame(ctx, state) is None
    state.credits_bytes = len(encoded) - 1
    frame = sender._build_next_data_frame(ctx, state)
    assert frame and frame[0].items == tuple(samples[:1])
    assert len(sender.dirty) == 2
    state.credits_bytes += 1
    frame = sender._build_next_data_frame(ctx, state)
    assert frame and frame[:2] == (expected, encoded)
    assert frame[4] == [LS.DirtyKey.from_sample(sample) for sample in samples]


def test_event_uid_control_character_contract_preserves_unicode() -> None:
    for ch in [chr(n) for n in range(128)] + ["λ", "液", "\u0085"]:
        sample = _sample(event_uid="edge-" + ch)
        message = Delta(SESSION, 1, 120, 9, (sample,))
        if ord(ch) < 32 or ord(ch) == 127:
            with pytest.raises(LS.LiveProtocolError):
                decode_live_message(encode_live_message(message))
        else:
            assert decode_live_message(encode_live_message(message)) == message


def test_pack_snapshot_split_at_frame_and_total_limits_across_index_digits() -> None:
    samples = [_sample(str(UUID(int=i)), value="温" * 1400) for i in range(1, 12)]
    expected = _pack_snapshot(samples, max_items_per_frame=1)
    sizes = [len(encode_live_message(chunk)) for chunk in expected]
    assert sizes[10] == sizes[9] + 1
    assert _pack_snapshot(samples, max_frame_bytes=max(sizes), max_snapshot_bytes=sum(sizes)) == expected
    for limits, code in [
        (dict(max_frame_bytes=min(sizes)), "SNAPSHOT_ITEM_TOO_LARGE"),
        (dict(max_frame_bytes=max(sizes), max_snapshot_bytes=sum(sizes) - 1), "SNAPSHOT_BYTE_LIMIT"),
        (dict(max_frame_bytes=max(sizes), max_snapshot_chunks=10), "SNAPSHOT_CHUNK_LIMIT"),
    ]:
        with pytest.raises(LS.SnapshotTooLarge) as exc:
            _pack_snapshot(samples, **limits)
        assert exc.value.code == code


@pytest.mark.parametrize("mixed", [False, True])
def test_450_samples_do_not_reencode_growing_prefixes(monkeypatch: pytest.MonkeyPatch, mixed: bool) -> None:
    # Count work rather than assert a runtime tied to the host's speed.
    samples = [
        _sample(str(UUID(int=i)), value='Đo "液位"\n' if mixed and i % 32 == 0 else i)
        for i in range(1, 451)
    ]
    ctx = _pack_context(samples)
    sender = LS.EdgeLiveSender(_callbacks(ctx))
    state = _pack_state()
    for sample in samples:
        sender.mark_dirty(sample)
    visits = 0

    def counted(message, *, limits):
        nonlocal visits
        visits += len(getattr(message, "items", ()))
        return encode_live_message(message, limits=limits)

    monkeypatch.setattr(LS, "encode_live_message", counted)
    chunks = _pack_snapshot(samples)
    assert [len(chunk.items) for chunk in chunks] == [250, 200]
    assert visits <= 2 * len(samples)
    visits = 0
    for expected in [samples[:250], samples[250:]]:
        frame = sender._build_next_data_frame(ctx, state)
        assert frame and frame[0].items == tuple(expected)
        assert decode_live_message(frame[1]) == frame[0]
        sender.dirty.ack_applied(frame[3])
        state.frame_seq += 1
    assert not len(sender.dirty)
    assert visits == len(samples)


def test_pending_version_skips_work_but_its_replacement_must_pass_policy(monkeypatch) -> None:
    first = _sample(seq=1)
    ctx = _pack_context([first])
    sender = LS.EdgeLiveSender(_callbacks(ctx))
    state = _pack_state()
    sender.mark_dirty(first)
    frame = sender._build_next_data_frame(ctx, state)
    assert frame is not None
    state.in_flight_versions.update(frame[3].items())

    checked = []
    authorize = LS.authorize_sample

    def record(sample, context, *, resource_id):
        checked.append(sample)
        return authorize(sample, context, resource_id=resource_id)

    monkeypatch.setattr(LS, "authorize_sample", record)
    assert sender._build_next_data_frame(ctx, state) is None
    assert not checked and len(sender.dirty) == 1

    second = replace(first, sample_seq=2, value=126.0)
    sender.mark_dirty(second)
    updated = sender._build_next_data_frame(ctx, state)
    assert updated and updated[0].items == (second,)
    assert checked == [second]
    assert sender.dirty.ack_applied(frame[3]) == 0
    assert len(sender.dirty) == 1

    denied = replace(ctx, export_scope={"denied_signal_ids": [second.source_id]})
    assert sender._build_next_data_frame(denied, state) is None
    assert checked == [second, second]
    assert len(sender.dirty) == 0


def test_two_bursts_keep_latest_when_one_sender_has_no_credit() -> None:
    # Reuse source IDs across installations. Stop credit on the second sender only.
    base = [_sample(str(UUID(int=i))) for i in range(1, 501)]
    ctx = _pack_context(base)
    senders = [LS.EdgeLiveSender(_callbacks(ctx)) for _ in range(2)]
    states = [_pack_state(), _pack_state()]
    states[1].credits_items = 0
    for seq in (1, 2):
        for origin, sender in enumerate(senders):
            for item in base:
                sender.mark_dirty(replace(item, sample_seq=seq, value=origin, event_uid=f"{origin}-{seq}-{item.source_id}"))
            assert len(sender.dirty) == 500
        assert senders[1]._build_next_data_frame(ctx, states[1]) is None
        for origin, sender in enumerate(senders):
            if origin == 1 and seq == 1:
                continue
            state = states[origin]
            state.credits_items = 500
            received = set()
            while len(sender.dirty):
                frame = sender._build_next_data_frame(ctx, state)
                assert frame is not None
                message = decode_live_message(frame[1])
                assert 0 < len(message.items) <= min(250, state.credits_items)
                assert len(frame[1]) <= state.credits_bytes
                for item in message.items:
                    assert (item.sample_seq, item.value) == (seq, origin)
                    assert item.source_id not in received
                    received.add(item.source_id)
                state.credits_items -= len(message.items)
                sender.dirty.ack_applied(frame[3])
                state.frame_seq += 1
            assert received == set(ctx.signal_resources)


@pytest.mark.skipif(os.getenv("FACTORIX_LIVE_HOUR_TEST") != "1", reason="opt-in 3.24M update capacity check")
def test_hour_disconnected_keeps_one_latest_version_per_source_and_origin() -> None:
    base = [_sample(str(UUID(int=i))) for i in range(1, 451)]
    buffers = [LS.BoundedDirtyBuffer(max_keys=450) for _ in range(2)]
    start = _dt("2026-12-18T00:00:00.000Z")
    for second in range(1, 3601):
        now = start + timedelta(seconds=second)
        for origin, buffer in enumerate(buffers):
            for item in base:
                updated = replace(
                    item, sample_seq=second, source_time=now, received_time=now, acquired_at=now,
                    value=origin, event_uid=f"{origin}-{second}-{item.source_id}",
                )
                assert buffer.mark(updated)
            assert len(buffer) == 450 and not buffer.overflow
    for origin, buffer in enumerate(buffers):
        latest = {entry.sample.source_id: entry.sample for entry in buffer.entries()}
        assert set(latest) == {item.source_id for item in base}
        for item in latest.values():
            assert (item.sample_seq, item.value, item.received_time) == (3600, origin, start + timedelta(hours=1))
            assert item.event_uid == f"{origin}-3600-{item.source_id}"


def test_worker_wakes_only_for_valid_ids_and_coalesces_repeats(monkeypatch) -> None:
    from factorix.transport.background import live_worker as worker

    event = asyncio.Event()
    monkeypatch.setattr(worker, "_pending_ready", event)
    monkeypatch.setattr(worker, "_pending", set())
    monkeypatch.setattr(worker, "_overflow", False)
    worker.note_committed_ids("invalid", "signal", [SIGNAL_ID])
    worker.note_committed_ids(TENANT_ID, "signal", ["invalid"])
    assert not event.is_set()
    worker.note_committed_ids(TENANT_ID, "signal", [SIGNAL_ID, SIGNAL_ID])
    assert event.is_set()
    assert worker._pending == {(TENANT_ID, LS.DirtyKey("signal", SIGNAL_ID))}


@pytest.mark.asyncio
async def test_idle_sender_wakes_without_poll_and_prioritizes_socket_when_both_ready() -> None:
    sender = LS.EdgeLiveSender(_callbacks())
    ws = FakeWS()
    sender.mark_dirty(_sample())
    wait = asyncio.create_task(sender._recv_until_dirty(ws, 30))
    done, _ = await asyncio.wait((wait,), timeout=1)
    assert wait in done
    with pytest.raises(TimeoutError):
        wait.result()
    # A message delivered with the notification is still processed.
    ws.incoming.put_nowait(b"control")
    assert await sender._recv_until_dirty(ws, 30) == b"control"


@pytest.mark.asyncio
async def test_idle_sender_cancels_receive_and_wake_on_shutdown() -> None:
    sender = LS.EdgeLiveSender(_callbacks())
    ws = FakeWS()
    pending = asyncio.create_task(sender._recv_until_dirty(ws, 30))
    await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    ws.incoming.put_nowait(b"still-available")
    assert await asyncio.wait_for(ws.recv(), timeout=1) == b"still-available"


def test_numeric_batch_retries_individual_limits_and_skips_invalid() -> None:
    samples = [_sample(value=1), _sample(str(UUID(int=42)), value=float("nan")), _sample(SIGNAL_ID_2, value=3)]
    ctx = _pack_context(samples)
    sender = LS.EdgeLiveSender(_callbacks(ctx))
    state = _pack_state()
    for sample in samples:
        sender.mark_dirty(sample)
    state.credits_bytes = len(encode_live_message(Delta(SESSION, 1, 120, 9, (samples[0],))))
    frame = sender._build_next_data_frame(ctx, state)
    assert frame and frame[0].items == (samples[0],)
    assert sender.stats.invalid_items_skipped == 1
    assert sender.dirty.keys() == [LS.DirtyKey.from_sample(sample) for sample in samples[::2]]


def test_snapshot_checkpoint_lists_present_and_missing_sources_bounded() -> None:
    ctx = _context(
        export_scope={"mode": "SELECTED", "resource_ids": [RESOURCE_ID, RESOURCE_ID_2]},
        scope_resource_ids=(RESOURCE_ID, RESOURCE_ID_2),
        signal_resources={SIGNAL_ID: RESOURCE_ID, SIGNAL_ID_2: RESOURCE_ID_2},
        model_resources={MODEL_ID: RESOURCE_ID},
    )
    checkpoint = LS.build_snapshot_checkpoint(
        context=ctx,
        samples=[_sample(SIGNAL_ID, seq=1, event_uid="e1")],
        catalog_rev=120,
        policy_rev=9,
        dirty_seq=3,
    )
    assert checkpoint["schema"] == "factorix.live.snapshot.checkpoint.v1"
    assert checkpoint["coverage"] == "FULL_AUTHORIZED_SCOPE"
    assert checkpoint["id_digest_semantics"] == "sha256(canonical_json(sorted(ids)))"
    assert checkpoint["catalog_rev"] == 120 and checkpoint["policy_rev"] == 9
    assert checkpoint["active_epoch"] == 4 and checkpoint["dirty_seq"] == 3
    assert checkpoint["scope"]["mode"] == "SELECTED"
    assert checkpoint["scope"]["source_kinds"] == ["signal", "model"]
    assert checkpoint["scope"]["resource_ids"] == [RESOURCE_ID, RESOURCE_ID_2]
    assert checkpoint["scope"]["resource_ids_count"] == 2
    assert checkpoint["scope"]["resource_ids_truncated"] is False
    assert len(checkpoint["scope"]["resource_ids_sha256"]) == 64
    assert checkpoint["scope"]["resource_ids_sha256"] == LS.canonical_hash(
        sorted([RESOURCE_ID, RESOURCE_ID_2])
    )
    assert checkpoint["present_source_ids"] == {"signal": [SIGNAL_ID], "model": []}
    assert checkpoint["missing_source_ids"] == {"signal": [SIGNAL_ID_2], "model": [MODEL_ID]}
    assert checkpoint["source_id_metadata"]["present"]["signal"]["count"] == 1
    assert checkpoint["source_id_metadata"]["present"]["signal"]["truncated"] is False
    assert checkpoint["source_id_metadata"]["present"]["signal"]["sha256"] == LS.canonical_hash([SIGNAL_ID])
    assert checkpoint["source_id_metadata"]["missing"]["signal"]["count"] == 1
    assert checkpoint["source_id_metadata"]["missing"]["signal"]["sha256"] == LS.canonical_hash([SIGNAL_ID_2])
    assert checkpoint["source_id_metadata"]["missing"]["model"]["count"] == 1
    assert len(checkpoint["source_id_metadata"]["missing"]["model"]["sha256"]) == 64

    # Authorized catalog lists stay bounded at the codec JSON list ceiling with full counts/digests.
    many_ids = sorted(f"aaaaaaaa-aaaa-4aaa-8aaa-{index:012x}" for index in range(520))
    big_ctx = _context(
        signal_resources={source_id: RESOURCE_ID for source_id in many_ids},
        model_resources={},
    )
    bounded = LS.build_snapshot_checkpoint(
        context=big_ctx,
        samples=[_sample(many_ids[0], seq=1, event_uid="e0")],
        catalog_rev=120,
        policy_rev=9,
        dirty_seq=0,
    )
    assert bounded["present_source_ids"] == {"signal": [many_ids[0]], "model": []}
    assert bounded["missing_source_ids"]["signal"] == many_ids[1:513]
    assert len(bounded["missing_source_ids"]["signal"]) == 512
    assert bounded["source_id_metadata"]["missing"]["signal"]["count"] == 519
    assert bounded["source_id_metadata"]["missing"]["signal"]["truncated"] is True
    assert len(bounded["source_id_metadata"]["missing"]["signal"]["sha256"]) == 64


@pytest.mark.asyncio
async def test_empty_snapshot_sends_missing_authorized_sources_without_invented_samples() -> None:
    ctx = _context()
    applied: list[SnapshotAck] = []

    async def on_snapshot_applied(c: LS.EdgeLiveContext, ack: LS.SnapshotAck) -> None:
        applied.append(ack)

    sender = LS.EdgeLiveSender(
        _callbacks(ctx, samples=[], on_snapshot_applied=on_snapshot_applied),
        config=_config(),
        stop_event=asyncio.Event(),
    )
    center = ScriptedCenter()
    # Empty snapshots are sent only as bounded coverage metadata; ACK must not activate streaming.
    with pytest.raises(LS.LiveSenderError) as exc:
        await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)
    assert exc.value.code == "SNAPSHOT_EMPTY"
    assert applied == []
    assert not any(isinstance(frame, SnapshotChunk) for frame in center.frames)
    begin = next(frame for frame in center.frames if isinstance(frame, SnapshotBegin))
    end = next(frame for frame in center.frames if isinstance(frame, SnapshotEnd))
    assert begin.expected_chunks == 0
    assert end.manifest.total_items == 0
    assert begin.checkpoint == end.checkpoint
    assert begin.checkpoint["present_source_ids"] == {"signal": [], "model": []}
    assert begin.checkpoint["missing_source_ids"] == {
        "signal": sorted([SIGNAL_ID, SIGNAL_ID_2]),
        "model": [MODEL_ID],
    }
    assert begin.checkpoint["coverage"] == "FULL_AUTHORIZED_SCOPE"
    assert sender.stats.snapshots_sent == 1
    assert sender.stats.snapshots_applied == 0


# --------------------------------------------------------------------------- pending SnapshotAck codec


def test_pending_snapshot_ack_decoder_and_rejections() -> None:
    raw = _snapshot_ack_raw(snapshot_id="snap-1", credit_items=5, credit_bytes=4096)
    ack = decode_live_message(raw)
    assert isinstance(ack, SnapshotAck)
    assert ack == SnapshotAck(
        session=SESSION,
        snapshot_id="snap-1",
        generation=GENERATION,
        credit_items=5,
        credit_bytes=4096,
    )
    assert ack.ack_kind == "APPLIED"
    assert "frame_seq" not in json.loads(raw)
    assert isinstance(decode_live_message(encode_live_message(Credit(session=SESSION, credit_items=1, credit_bytes=10))), Credit)
    normal_ack = encode_live_message(
        LiveAck(session=SESSION, frame_seq=1, ack_kind="APPLIED", credit_items=1, credit_bytes=10)
    )
    assert isinstance(decode_live_message(normal_ack), LiveAck)

    for kwargs, expected in [
        ({"ack_kind": "STAGED"}, ErrorCode.INVALID_FIELD),
        ({"ack_kind": "DUPLICATE"}, ErrorCode.INVALID_FIELD),
        ({"ack_kind": "REJECTED"}, ErrorCode.INVALID_FIELD),
        ({"extra": {"frame_seq": 1}}, ErrorCode.INVALID_FIELD),
        ({"extra": {"token": "self-declared"}}, ErrorCode.UNKNOWN_FIELD),
    ]:
        with pytest.raises(LiveProtocolError) as exc:
            decode_live_message(_snapshot_ack_raw(snapshot_id="snap-1", **kwargs))
        assert exc.value.code == expected
    missing_snapshot = json.loads(raw)
    missing_snapshot.pop("snapshot_id")
    with pytest.raises(LiveProtocolError) as exc2:
        decode_live_message(json.dumps(missing_snapshot))
    assert exc2.value.code == ErrorCode.MISSING_FIELD
    with pytest.raises(LiveProtocolError) as exc3:
        decode_live_message(_snapshot_ack_raw(snapshot_id="snap-1", credit_items=LiveSessionLimits().max_credit_items + 1))
    assert exc3.value.code == ErrorCode.VALUE_OUT_OF_RANGE
    with pytest.raises(LiveProtocolError) as exc4:
        decode_live_message(_snapshot_ack_raw(snapshot_id="snap-1", extra={"x": 1}).replace(",", ",,", 1))
    assert exc4.value.code == ErrorCode.INVALID_JSON
    with pytest.raises(LiveProtocolError) as exc5:
        decode_live_message('{"version":1,"version":1,"type":"LIVE_ACK"}')
    assert exc5.value.code == ErrorCode.DUPLICATE_JSON_KEY


# --------------------------------------------------------------------------- session flow


@pytest.mark.asyncio
async def test_session_snapshot_negotiation_pending_ack_and_manifest() -> None:
    stop = asyncio.Event()
    applied: list[tuple[LS.EdgeLiveContext, LS.SnapshotAck]] = []

    async def on_snapshot_applied(ctx: LS.EdgeLiveContext, ack: LS.SnapshotAck) -> None:
        applied.append((ctx, ack))
        stop.set()

    ctx = _context()
    limits = LiveSessionLimits(
        max_frame_bytes=256 * 1024,
        max_items_per_frame=2,
        max_in_flight_frames=2,
        max_snapshot_items=10,
        max_snapshot_bytes=20000,
        max_snapshot_chunks=5,
        snapshot_ttl_ms=5000,
        max_credit_items=4,
        max_credit_bytes=4096,
    )
    samples = [
        _sample(SIGNAL_ID, seq=1, event_uid="e1"),
        _sample(SIGNAL_ID_2, seq=2, event_uid="e2"),
        _sample(MODEL_ID, source_kind="model", seq=None, event_uid="m1", value={"public": 1}),
    ]
    sender = LS.EdgeLiveSender(
        _callbacks(ctx, samples=samples, on_snapshot_applied=on_snapshot_applied),
        config=_config(),
        stop_event=stop,
    )
    center = ScriptedCenter(limits=limits, snapshot_credits=(3, 2048))
    await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)

    assert len(applied) == 1
    assert applied[0][1].ack_kind == "APPLIED"
    assert sender.stats.successful_handshakes == 1
    assert sender.stats.snapshots_sent == 1
    assert sender.stats.snapshots_applied == 1
    assert not any(isinstance(frame, (Delta, Observed)) for frame in center.frames)

    hello = center.frames[0]
    assert isinstance(hello, Hello)
    assert hello.catalog_rev == 120 and hello.policy_rev == 9
    begin = next(frame for frame in center.frames if isinstance(frame, SnapshotBegin))
    chunks = [frame for frame in center.frames if isinstance(frame, SnapshotChunk)]
    end = next(frame for frame in center.frames if isinstance(frame, SnapshotEnd))
    assert begin.session == SESSION and begin.generation == GENERATION
    assert begin.expected_chunks == 2
    assert begin.checkpoint == end.checkpoint
    assert begin.checkpoint["catalog_rev"] == 120
    assert begin.checkpoint["policy_rev"] == 9
    assert begin.checkpoint["active_epoch"] == 4
    assert begin.checkpoint["coverage"] == "FULL_AUTHORIZED_SCOPE"
    assert begin.checkpoint["scope"]["mode"] == "ALL"
    assert begin.checkpoint["present_source_ids"] == {
        "signal": sorted([SIGNAL_ID, SIGNAL_ID_2]),
        "model": [MODEL_ID],
    }
    assert begin.checkpoint["missing_source_ids"] == {"signal": [], "model": []}
    assert [chunk.index for chunk in chunks] == [0, 1]
    for chunk in chunks:
        assert chunk.chunk_hash == snapshot_chunk_hash(chunk.index, chunk.items)
        assert len(chunk.items) <= 2
    assert end.complete is True
    assert end.manifest.total_items == 3
    assert end.manifest.chunk_count == 2
    sorted_samples = sorted(samples, key=lambda item: (item.source_kind, item.source_id, item.field_path or ""))
    assert end.manifest.content_hash == snapshot_content_hash(sorted_samples)
    assert end.manifest.counts_by_kind == {"signal": 2, "model": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(("offered", "accepted"), [
    (("live-v1",), ("live-v1",)),
    (("live-v1", "future-v2"), ("live-v1",)),
    (("live-v1",), ("live-v1", "future-v2")),
    (("live-v1", "future-v2"), ("live-v1", "future-v2")),
])
async def test_mutual_live_v1_keeps_v1_frames_and_starts_a_fresh_snapshot(offered, accepted):
    ctx = _context()
    stop = asyncio.Event()
    applied = []

    async def on_snapshot(_context, ack):
        applied.append(ack.session)
        stop.set()

    sender = LS.EdgeLiveSender(_callbacks(ctx, on_snapshot_applied=on_snapshot),
                               config=_config(capabilities=offered), stop_event=stop)
    for session in ("one", "two"):
        stop.clear()
        center = ScriptedCenter(session=session, accept_capabilities=accepted if session == "one" else ("live-v1",))
        await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)
        assert [type(frame) for frame in center.frames] == [Hello, SnapshotBegin, SnapshotChunk, SnapshotEnd]
        assert center.frames[0].capabilities == offered
        assert all(frame.version == 1 for frame in center.frames)
    assert applied == ["one", "two"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["LIVE_HELLO_REQUIRED", "UNSUPPORTED_PROTOCOL_VERSION", "UNKNOWN_FIELD", "POLICY_CHANGED"])
async def test_handshake_rejection_is_not_an_ack_or_a_successful_session(reason):
    ctx = _context()
    sender = LS.EdgeLiveSender(_callbacks(ctx), config=_config())
    socket = FakeWS()
    socket.incoming.put_nowait(encode_live_message(ResyncRequired(SESSION, reason, {"action": "snapshot"})))
    with pytest.raises(LS.LiveSenderError) as exc:
        await asyncio.wait_for(sender.run_session(socket, ctx), timeout=2)
    assert exc.value.code == ("REMOTE_RESYNC" if reason == "POLICY_CHANGED" else "INCOMPATIBLE_CAPABILITIES")
    assert sender.stats.successful_handshakes == sender.stats.snapshots_sent == sender.stats.frames_applied == 0
    assert len(socket.sent) == 1 and isinstance(decode_live_message(socket.sent[0]), Hello)


@pytest.mark.asyncio
async def test_accept_cannot_enable_live_v1_without_a_matching_offer():
    ctx = _context()
    sender = LS.EdgeLiveSender(_callbacks(ctx), config=_config(capabilities=("future-v2",)))
    center = ScriptedCenter()
    with pytest.raises(LS.LiveSenderError) as exc:
        await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)
    assert exc.value.code == "INCOMPATIBLE_CAPABILITIES"
    assert len(center.frames) == 1 and sender.stats.snapshots_sent == 0


@pytest.mark.asyncio
async def test_session_rejects_mismatched_snapshot_ack_and_capabilities() -> None:
    ctx = _context()
    stop = asyncio.Event()
    called: list[Any] = []

    async def on_snapshot_applied(c: LS.EdgeLiveContext, ack: LS.SnapshotAck) -> None:
        called.append(ack)

    # Wrong snapshot_id in SnapshotAck must fail closed and not invoke persistence callback.
    sender = LS.EdgeLiveSender(
        _callbacks(ctx, on_snapshot_applied=on_snapshot_applied),
        config=_config(),
        stop_event=stop,
    )
    center = ScriptedCenter(
        snapshot_ack_hook=lambda end: _snapshot_ack_raw(
            session=SESSION,
            snapshot_id="different-snapshot",
            generation=end.generation,
            credit_items=1,
            credit_bytes=100,
        )
    )
    with pytest.raises(LS.LiveSenderError) as exc:
        await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)
    assert exc.value.code == "SNAPSHOT_ACK_MISMATCH"
    assert called == []

    # Missing required capability rejects negotiation.
    sender2 = LS.EdgeLiveSender(_callbacks(ctx), config=_config(), stop_event=stop)
    center2 = ScriptedCenter(accept_capabilities=("live.v1",))
    with pytest.raises(LS.LiveSenderError) as exc2:
        await asyncio.wait_for(sender2.run_session(center2.ws, ctx), timeout=2)
    assert exc2.value.code == "INCOMPATIBLE_CAPABILITIES"

    # Revision mismatch rejects negotiation.
    sender3 = LS.EdgeLiveSender(_callbacks(ctx), config=_config(), stop_event=stop)
    center3 = ScriptedCenter(accept_policy_rev=99)
    with pytest.raises(LS.LiveSenderResync) as exc3:
        await asyncio.wait_for(sender3.run_session(center3.ws, ctx), timeout=2)
    assert exc3.value.code == "NEGOTIATED_REVISION_MISMATCH"


@pytest.mark.asyncio
async def test_session_delta_and_observed_classification_with_ack_checks() -> None:
    ctx = _context()
    stop = asyncio.Event()
    applied_frames: list[tuple[LiveAck, tuple[LiveSample, ...]]] = []

    async def on_frame_applied(c: LS.EdgeLiveContext, ack: LiveAck, items: tuple[LiveSample, ...]) -> None:
        applied_frames.append((ack, items))
        if len(applied_frames) >= 2:
            stop.set()

    base = _sample(value=125.0, seq=10, event_uid="e10")
    callbacks = _callbacks(ctx, samples=[base], on_frame_applied=on_frame_applied)
    sender = LS.EdgeLiveSender(callbacks, config=_config(), stop_event=stop)
    center = ScriptedCenter()

    # Start the session, then queue dirty entries after snapshot ack processing.
    # ScriptedCenter sends ACCEPT and SnapshotAck immediately, so preload dirty entries that are newer
    # than the snapshot sample and verify both Delta and Observed frames are produced.
    observed = _sample(
        SIGNAL_ID,
        value=125.0,
        quality="GOOD",
        seq=11,
        event_uid="e11",
        received_time="2026-12-18T03:00:06.000Z",
        acquired_at="2026-12-18T03:00:06.020Z",
    )
    delta = _sample(
        SIGNAL_ID_2,
        value=200.0,
        seq=12,
        event_uid="e12",
        received_time="2026-12-18T03:00:06.010Z",
        acquired_at="2026-12-18T03:00:06.030Z",
    )
    sender.mark_dirty(observed)
    sender.mark_dirty(delta)
    await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)

    data_frames = [f for f in center.frames if isinstance(f, (Delta, Observed))]
    assert [type(f) for f in data_frames] == [Observed, Delta]
    assert data_frames[0].items[0] == observed
    assert data_frames[1].items[0] == delta
    assert [ack.frame_seq for ack, _ in applied_frames] == [
        data_frames[0].frame_seq,
        data_frames[1].frame_seq,
    ]
    assert len(sender.dirty) == 0
    assert sender.stats.frames_applied == 2


@pytest.mark.asyncio
async def test_spare_credit_wakes_sender_while_first_ack_is_pending() -> None:
    """A fresh sample arriving during recv may use the negotiated second slot."""
    ctx = _context()
    stop = asyncio.Event()
    applied = []

    async def on_applied(context, ack, items):
        applied.append(ack.frame_seq)
        if len(applied) == 2:
            stop.set()

    sender = LS.EdgeLiveSender(
        _callbacks(ctx, samples=[_sample(seq=1)], on_frame_applied=on_applied),
        config=_config(flush_interval_ms=5000, ack_timeout_s=5.0),
        stop_event=stop,
    )
    first = _sample(SIGNAL_ID_2, seq=1, event_uid="first")
    second = _sample(seq=2, event_uid="second", value=2.0)
    sender.mark_dirty(first)
    frames = []

    def hold_first_ack(frame):
        frames.append(frame)
        if len(frames) == 2:
            for sent in frames:
                ack = LiveAck(SESSION, sent.frame_seq, "APPLIED", 250, 256 * 1024)
                center.ws.incoming.put_nowait(encode_live_message(ack))

    center = ScriptedCenter(data_ack_hook=hold_first_ack)
    receive = center.ws.recv
    waiting = asyncio.Event()

    async def recv():
        if len(frames) == 1:
            waiting.set()
        return await receive()

    center.ws.recv = recv
    async with asyncio.timeout(2):
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(sender.run_session(center.ws, ctx))
            await waiting.wait()
            sender.mark_dirty(second)

    assert [frame.items for frame in frames] == [(first,), (second,)]
    assert applied == [frame.frame_seq for frame in frames]
    assert len(sender.dirty) == 0


@pytest.mark.asyncio
async def test_credit_stall_coalesces_to_latest_and_respects_in_flight_bounds() -> None:
    ctx = _context()
    stop = asyncio.Event()
    limits = LiveSessionLimits(max_items_per_frame=1, max_credit_items=1, max_credit_bytes=4096, max_in_flight_frames=2)
    base = _sample(SIGNAL_ID, seq=1, event_uid="base")
    applied: list[tuple[LiveAck, tuple[LiveSample, ...]]] = []

    async def on_frame_applied(c: LS.EdgeLiveContext, ack: LiveAck, items: tuple[LiveSample, ...]) -> None:
        applied.append((ack, items))
        if len(applied) >= 2:
            stop.set()

    sender = LS.EdgeLiveSender(
        _callbacks(ctx, samples=[base], on_frame_applied=on_frame_applied),
        config=_config(flush_interval_ms=5, ack_timeout_s=2.0),
        stop_event=stop,
    )
    old_dirty = _sample(SIGNAL_ID_2, value=1.0, seq=1, event_uid="d1")
    sender.mark_dirty(old_dirty)

    holder: dict[str, Any] = {}

    def data_ack_hook(message: Any) -> str | None:
        if len(applied) == 0 and "first_ack_sent" not in holder:
            holder["first_ack_sent"] = True
            loop = asyncio.get_running_loop()
            # While credit is zero, coalesce SIGNAL_ID_2 to a newer version before ACK/credit arrives.
            newer = _sample(
                SIGNAL_ID_2,
                value=9.0,
                seq=2,
                event_uid="d2",
                received_time="2026-12-18T03:00:07.000Z",
                acquired_at="2026-12-18T03:00:07.020Z",
            )
            loop.call_soon(sender.mark_dirty, newer)
            ack = encode_live_message(
                LiveAck(
                    session=SESSION,
                    frame_seq=message.frame_seq,
                    ack_kind="APPLIED",
                    credit_items=1,
                    credit_bytes=4096,
                )
            )
            loop.call_later(0.03, center_holder["center"].ws.incoming.put_nowait, ack)
            return None
        return encode_live_message(
            LiveAck(
                session=SESSION,
                frame_seq=message.frame_seq,
                ack_kind="APPLIED",
                credit_items=1,
                credit_bytes=4096,
            )
        )

    center = ScriptedCenter(
        limits=limits,
        snapshot_credits=(1, 4096),
        data_ack_hook=data_ack_hook,
    )
    center_holder = {"center": center}

    # Make old_dirty visible only for the first frame; newer replaces it during the credit stall.
    await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=3)
    data_frames = [f for f in center.frames if isinstance(f, (Delta, Observed))]
    assert len(data_frames) == 2
    assert all(len(f.items) == 1 for f in data_frames)
    # Second frame must carry the coalesced latest value 9.0, not stale 1.0.
    assert data_frames[0].items[0].value == 1.0
    assert data_frames[1].items[0].value == 9.0
    assert len(sender.dirty) == 0


@pytest.mark.asyncio
async def test_staged_ack_keeps_dirty_until_applied_and_rejected_drops_only_sent_version() -> None:
    ctx = _context()
    stop = asyncio.Event()
    applied: list[LiveAck] = []

    async def on_frame_applied(c: LS.EdgeLiveContext, ack: LiveAck, items: tuple[LiveSample, ...]) -> None:
        applied.append(ack)
        stop.set()

    base = _sample(SIGNAL_ID, seq=1, event_uid="base")
    sender = LS.EdgeLiveSender(
        _callbacks(ctx, samples=[base], on_frame_applied=on_frame_applied),
        config=_config(flush_interval_ms=5, ack_timeout_s=2.0),
        stop_event=stop,
    )
    dirty = _sample(SIGNAL_ID, value=50.0, seq=2, event_uid="e2")
    sender.mark_dirty(dirty)
    holder: dict[str, Any] = {}

    def data_ack_hook(message: Any) -> str | None:
        loop = asyncio.get_running_loop()
        if "staged" not in holder:
            holder["staged"] = True
            staged = encode_live_message(
                LiveAck(
                    session=SESSION,
                    frame_seq=message.frame_seq,
                    ack_kind="STAGED",
                    credit_items=0,
                    credit_bytes=0,
                )
            )
            applied_raw = encode_live_message(
                LiveAck(
                    session=SESSION,
                    frame_seq=message.frame_seq,
                    ack_kind="APPLIED",
                    credit_items=250,
                    credit_bytes=256 * 1024,
                )
            )
            loop.call_later(0.03, center_holder["center"].ws.incoming.put_nowait, applied_raw)
            return staged
        return None

    center = ScriptedCenter(limits=LiveSessionLimits(max_credit_items=250), data_ack_hook=data_ack_hook)
    center_holder = {"center": center}
    await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=3)
    assert sender.stats.frames_staged == 1
    assert sender.stats.frames_applied == 1
    assert len(applied) == 1
    assert len(sender.dirty) == 0


@pytest.mark.asyncio
async def test_rejected_ack_and_invalid_ack_checks() -> None:
    ctx = _context()
    base = _sample(SIGNAL_ID, seq=1, event_uid="base")

    # Rejected ACK drops only the rejected version, does not update baseline, and callback runs.
    stop = asyncio.Event()
    rejected_acks: list[LiveAck] = []

    async def on_rejected(c: LS.EdgeLiveContext, ack: LiveAck) -> None:
        rejected_acks.append(ack)
        stop.set()

    sender = LS.EdgeLiveSender(
        _callbacks(ctx, samples=[base], on_frame_rejected=on_rejected),
        config=_config(),
        stop_event=stop,
    )
    dirty = _sample(SIGNAL_ID, value=7.0, seq=2, event_uid="e2")
    sender.mark_dirty(dirty)
    center = ScriptedCenter(
        data_ack_hook=lambda message: encode_live_message(
            LiveAck(session=SESSION, frame_seq=message.frame_seq, ack_kind="REJECTED", credit_items=250, credit_bytes=256 * 1024)
        )
    )
    await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)
    assert sender.stats.frames_rejected == 1
    assert len(rejected_acks) == 1
    assert len(sender.dirty) == 0
    assert sender.stats.frames_applied == 0

    # Unknown frame_seq ACK fails closed.
    stop2 = asyncio.Event()
    sender2 = LS.EdgeLiveSender(_callbacks(ctx, samples=[base]), config=_config(), stop_event=stop2)
    sender2.mark_dirty(dirty)
    center2 = ScriptedCenter(
        data_ack_hook=lambda message: encode_live_message(
            LiveAck(session=SESSION, frame_seq=message.frame_seq + 99, ack_kind="APPLIED", credit_items=250, credit_bytes=256 * 1024)
        )
    )
    with pytest.raises(LS.LiveSenderError) as exc:
        await asyncio.wait_for(sender2.run_session(center2.ws, ctx), timeout=2)
    assert exc.value.code == "UNKNOWN_FRAME_SEQ"

    # Wrong session ACK fails closed.
    stop3 = asyncio.Event()
    sender3 = LS.EdgeLiveSender(_callbacks(ctx, samples=[base]), config=_config(), stop_event=stop3)
    sender3.mark_dirty(dirty)
    center3 = ScriptedCenter(
        data_ack_hook=lambda message: encode_live_message(
            LiveAck(session="other-session", frame_seq=message.frame_seq, ack_kind="APPLIED", credit_items=250, credit_bytes=256 * 1024)
        )
    )
    with pytest.raises(LS.LiveSenderError) as exc2:
        await asyncio.wait_for(sender3.run_session(center3.ws, ctx), timeout=2)
    assert exc2.value.code == "SESSION_MISMATCH"


@pytest.mark.asyncio
async def test_resync_required_preserves_dirty_and_oversized_item_is_dropped_without_truncation() -> None:
    ctx = _context()
    base = _sample(SIGNAL_ID, seq=1, event_uid="base")

    # RESYNC_REQUIRED closes the session without clearing dirty data.
    stop = asyncio.Event()
    sender = LS.EdgeLiveSender(_callbacks(ctx, samples=[base]), config=_config(), stop_event=stop)
    dirty = _sample(SIGNAL_ID_2, value=3.0, seq=2, event_uid="e2")
    sender.mark_dirty(dirty)
    center = ScriptedCenter(
        data_ack_hook=lambda message: encode_live_message(
            ResyncRequired(session=SESSION, reason="POLICY_CHANGED", scope={"source_kinds": ["signal"]})
        )
    )
    with pytest.raises(LS.LiveSenderResync) as exc:
        await asyncio.wait_for(sender.run_session(center.ws, ctx), timeout=2)
    assert exc.value.code == "REMOTE_RESYNC"
    assert len(sender.dirty) == 1

    # Oversized invalid item is skipped (never truncated or sent) and valid next item still flows.
    stop2 = asyncio.Event()
    applied: list[tuple[LiveSample, ...]] = []

    async def on_applied(c: LS.EdgeLiveContext, ack: LiveAck, items: tuple[LiveSample, ...]) -> None:
        applied.append(items)
        stop2.set()

    sender2 = LS.EdgeLiveSender(
        _callbacks(ctx, samples=[base], on_frame_applied=on_applied),
        config=_config(),
        stop_event=stop2,
    )
    oversized = _sample(SIGNAL_ID, value="x" * 9000, seq=5, event_uid="big")
    valid = _sample(
        SIGNAL_ID_2,
        value=4.0,
        seq=6,
        event_uid="ok",
        received_time="2026-12-18T03:00:08.000Z",
        acquired_at="2026-12-18T03:00:08.020Z",
    )
    sender2.mark_dirty(oversized)
    sender2.mark_dirty(valid)
    center2 = ScriptedCenter()
    await asyncio.wait_for(sender2.run_session(center2.ws, ctx), timeout=2)
    data_frames = [f for f in center2.frames if isinstance(f, (Delta, Observed))]
    assert len(data_frames) == 1
    assert [item.value for item in data_frames[0].items] == [4.0]
    assert sender2.stats.oversized_items_skipped == 1
    assert len(applied) == 1


@pytest.mark.asyncio
async def test_context_scope_change_and_revoked_key_pruning() -> None:
    base = _sample(SIGNAL_ID, seq=1, event_uid="base")
    ctx = _context()
    stop = asyncio.Event()
    callbacks = _callbacks(ctx, samples=[base], on_snapshot_applied=lambda c, ack: _set_stop(stop))
    sender = LS.EdgeLiveSender(callbacks, config=_config(), stop_event=stop)
    # Out-of-scope signal is pruned before snapshot/delta; denied scope change during session forces resync.
    denied = _context(export_scope={"mode": "ALL", "denied_signal_ids": [SIGNAL_ID_2]})
    sender.mark_dirty(_sample(SIGNAL_ID_2, value=1.0, seq=1, event_uid="d1"))
    LS._prune_dirty_for_context(sender.dirty, denied, sender.stats)
    assert len(sender.dirty) == 0
    assert sender.stats.items_pruned == 1

    changed_box = {"ctx": ctx}
    callbacks2 = LS.LiveSenderCallbacks(
        load_context=lambda: _return_async(changed_box["ctx"]),
        read_snapshot=lambda c, limits: _return_async([base]),
    )
    sender2 = LS.EdgeLiveSender(
        callbacks2,
        config=_config(scope_revalidate_s=0.0),
        stop_event=asyncio.Event(),
    )
    changed_box["ctx"] = _context(policy_rev=10, policy={"revision": 10, "default_mode": "LATEST", "rules_json": []})
    with pytest.raises(LS.LiveSenderResync) as exc:
        await asyncio.wait_for(sender2.run_session(ScriptedCenter().ws, ctx), timeout=2)
    assert exc.value.code == "CONTEXT_CHANGED"


async def _set_stop(stop: asyncio.Event) -> None:
    stop.set()


async def _return_async(value: Any) -> Any:
    return value


@pytest.mark.asyncio
async def test_outer_loop_backoff_paused_and_cleanup() -> None:
    # Paused / unpaired context waits without calling connect.
    stop = asyncio.Event()
    sleeps: list[float] = []

    async def sleeper(delay: float) -> None:
        sleeps.append(delay)
        stop.set()

    callbacks = LS.LiveSenderCallbacks(load_context=lambda: _return_async(None))
    sender = LS.EdgeLiveSender(
        callbacks,
        config=_config(idle_wait_s=0.5),
        stop_event=stop,
        sleep_func=sleeper,
    )
    stats = await sender.run()
    assert stats.paused_skips == 1
    assert sleeps == [0.5]
    assert stats.reconnects == 0

    # Connect failures back off within 1..30s bounds with jitter, no hot loop.
    stop2 = asyncio.Event()
    delays: list[float] = []
    attempts = {"n": 0}

    async def fail_connect(endpoint: str, fingerprint: str, token: str) -> Any:
        attempts["n"] += 1
        raise AppError(403, "LIVE_PEER_NOT_ENROLLED", "denied")

    async def sleeper2(delay: float) -> None:
        delays.append(delay)
        if len(delays) >= 2:
            stop2.set()

    ctx = _context()
    callbacks2 = LS.LiveSenderCallbacks(load_context=lambda: _return_async(ctx))
    sender2 = LS.EdgeLiveSender(
        callbacks2,
        config=_config(min_backoff_s=1.0, max_backoff_s=30.0),
        connect=fail_connect,
        stop_event=stop2,
        sleep_func=sleeper2,
        rng=random.Random(7),
    )
    stats2 = await sender2.run()
    assert attempts["n"] == 2
    assert stats2.reconnects == 2
    assert stats2.last_error == "LIVE_PEER_NOT_ENROLLED"
    assert len(delays) == 2
    assert all(0.8 <= d <= 30.0 for d in delays)
    assert delays[1] >= delays[0] * 0.9

    # Successful session closes its socket when stopped.
    stop3 = asyncio.Event()
    ctx3 = _context()
    center = ScriptedCenter()
    ws_holder: dict[str, Any] = {}

    async def fake_connect(endpoint: str, fingerprint: str, token: str) -> Any:
        assert token == "edge-secret-token"
        ws_holder["ws"] = center.ws
        return center.ws

    callbacks3 = LS.LiveSenderCallbacks(
        load_context=lambda: _return_async(ctx3),
        read_snapshot=lambda c, limits: _return_async([_sample()]),
        on_snapshot_applied=lambda c, ack: _set_stop(stop3),
    )
    sender3 = LS.EdgeLiveSender(
        callbacks3,
        config=_config(),
        connect=fake_connect,
        stop_event=stop3,
    )
    stats3 = await asyncio.wait_for(sender3.run(), timeout=3)
    assert stats3.successful_handshakes == 1
    assert stats3.snapshots_applied == 1
    assert ws_holder["ws"].closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["snapshot", "latest"])
async def test_epoch_change_before_read_requires_resnapshot_without_reading_old_rows(path: str) -> None:
    ctx = _context(active_epoch=4)
    factory = FakeFactory({"telemetry_generations": [{"active_epoch": 5}]})
    with pytest.raises(LS.LiveSenderResync) as exc:
        if path == "snapshot":
            await LS.read_pg_committed_snapshot(factory, context=ctx, limits=LiveSessionLimits())
        else:
            await LS.read_pg_latest_for_keys(factory, context=ctx, keys=[LS.DirtyKey("signal", SIGNAL_ID)])
    assert exc.value.code == "CONTEXT_CHANGED"
    assert factory.sessions[0].rolled_back
    assert not any("latest_signal_state" in sql or "model_state" in sql for sql in factory.sessions[0].statements)


@pytest.mark.asyncio
@pytest.mark.parametrize("full", [True, False])
async def test_reconciliation_reads_once_and_preserves_newer_pending_sample(full: bool) -> None:
    ctx = _context()
    old = _sample()
    newer = _sample(seq=5, value=8.0, received_time="2026-12-18T03:00:10.000Z", event_uid="e5")
    reads = []

    async def snapshot(context):
        reads.append("all")
        return [old]

    async def latest(context, keys):
        assert list(keys) == [LS.DirtyKey.from_sample(old)]
        reads.append("keys")
        return [old]

    callbacks = _callbacks(ctx, enumerate_latest=snapshot if full else None, load_latest=latest)
    sender = LS.EdgeLiveSender(callbacks)
    sender.mark_dirty(newer)
    await sender._reconcile_latest(ctx)
    assert reads == (["all"] if full else ["keys"])
    assert [entry.sample for entry in sender.dirty.entries()] == [newer]


@pytest.mark.asyncio
async def test_reconciliation_propagates_epoch_fence_without_using_old_keys() -> None:
    async def changed(context):
        raise LS.LiveSenderResync("CONTEXT_CHANGED", "epoch changed")

    async def forbidden(context, keys):
        pytest.fail("a stale context cannot be reused for a second read")

    sender = LS.EdgeLiveSender(_callbacks(enumerate_latest=changed, load_latest=forbidden))
    sender.mark_dirty(_sample())
    with pytest.raises(LS.LiveSenderResync) as exc:
        await sender._reconcile_latest(_context())
    assert exc.value.code == "CONTEXT_CHANGED"
    assert len(sender.dirty) == 1


@pytest.mark.parametrize(("field", "code"), [("event_uid", "INVALID_EVENT_UID"), ("field_path", "INVALID_FIELD_PATH")])
def test_live_identifier_controls_and_utf8_limits(field: str, code: str) -> None:
    sample = _sample()
    for value in ("Đ" * 128, "℃ Live", "x\u0085", "x\u2028", " "):
        LS._validate_sample_times(replace(sample, **{field: value}))
    for value in ("", "Đ" * 129, *(f"a{chr(i)}b" for i in (*range(32), 127))):
        with pytest.raises(LS.LiveSenderError) as exc:
            LS._validate_sample_times(replace(sample, **{field: value}))
        assert exc.value.code == code
