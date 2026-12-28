import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect

from factorix.platform.errors import AppError
from factorix.transport.ws.replication_live import _run_frames
from factorix_core.contracts.replication_live import (
    Accept, Credit, Delta, Hello, LiveAck, LiveSample, ResyncRequired, SnapshotAck,
    SnapshotBegin, SnapshotChunk, SnapshotEnd, SnapshotManifest, SnapshotScope,
    decode_live_message, encode_live_message, snapshot_chunk_hash, snapshot_content_hash,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(("caps", "extra", "reason"), [
    (("live-v1", "future-v2"), {}, None),
    (("future-v2",), {}, "LIVE_HELLO_REQUIRED"),
    (("live-v1",), {"future_optional": True}, "UNKNOWN_FIELD"),
    (("live-v1",), {"version": 2}, "UNSUPPORTED_PROTOCOL_VERSION"),
])
async def test_hello_negotiates_only_implemented_tokens_and_refuses_unknown_structure(caps, extra, reason):
    hello = json.loads(encode_live_message(Hello(3, 1, caps)))
    socket, apply = AsyncMock(), AsyncMock()
    socket.receive.side_effect = [
        {"type": "websocket.receive", "bytes": json.dumps({**hello, **extra}).encode()},
        {"type": "websocket.disconnect", "code": 1000},
    ]
    if reason:
        await _run_frames(socket, {}, apply)
        apply.assert_not_awaited()
        socket.close.assert_awaited_once_with(code=1008)
    else:
        with pytest.raises(WebSocketDisconnect):
            await _run_frames(socket, {}, apply)
        apply.assert_awaited_once()
        assert apply.await_args.kwargs["check_only"]
    socket.send_bytes.assert_awaited_once()
    reply = decode_live_message(socket.send_bytes.await_args.args[0])
    if reason:
        assert isinstance(reply, ResyncRequired) and reply.reason == reason
    else:
        assert isinstance(reply, Accept) and reply.capabilities == ("live-v1",)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "rollback", "wrong-session", "empty"])
async def test_center_socket_sends_snapshot_ack_only_after_complete_apply(case):
    messages = []
    applied = []
    origin, tenant = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    sample = LiveSample("signal", str(uuid4()), 1, 1, "event-a", now, now, now, 10, "GOOD")
    items = () if case == "empty" else (sample,)

    class Socket:
        async def accept(self):
            pass

        async def receive(self):
            if not messages:
                frame = Hello(3, 1, ("live-v1",))
            else:
                sid = messages[0].session
                frames = [
                    SnapshotBegin(sid if case != "wrong-session" else "old-session", "snapshot-a", "gen-a", 3, 1,
                                  SnapshotScope(str(tenant), str(origin), ("signal",)), {"cutoff": 1}, 1),
                    SnapshotChunk(sid, "snapshot-a", "gen-a", 3, 1, 0, snapshot_chunk_hash(0, items), items),
                    SnapshotEnd(sid, "snapshot-a", "gen-a", 3, 1, {"cutoff": 1}, True,
                                SnapshotManifest(len(items), 1, snapshot_content_hash(items), {"signal": len(items)})),
                    Delta(sid, 1, 3, 1, (sample,)),
                ]
                index = self.receives
                if index == len(frames):
                    return {"type": "websocket.disconnect", "code": 1000}
                frame = frames[index]
                self.receives += 1
            return {"type": "websocket.receive", "bytes": encode_live_message(frame)}

        receives = 0
        async def send_bytes(self, data):
            message = decode_live_message(data)
            if isinstance(message, SnapshotAck):
                assert applied == ["snapshot"]
            messages.append(message)

        async def close(self, *, code):
            assert code == 1008

    async def apply(_catalog, _policy, rows, _received, *, snapshot=False, check_only=False, roots=(), checkpoint=None):
        if check_only:
            assert rows == ()
            return
        if case == "rollback":
            raise AppError(409, "LIVE_WRITE_ROLLED_BACK", "Controlled transaction failure.")
        assert rows == (sample,)
        applied.append("snapshot" if snapshot else "delta")

    peer = {"origin_tenant_id": tenant, "origin_installation_id": origin}
    if case == "valid":
        with pytest.raises(WebSocketDisconnect):
            await _run_frames(Socket(), peer, apply)
        assert [type(frame) for frame in messages] == [Accept, Credit, SnapshotAck, LiveAck]
        assert applied == ["snapshot", "delta"]
    else:
        await _run_frames(Socket(), peer, apply)
        assert isinstance(messages[-1], ResyncRequired)
        assert not any(isinstance(frame, SnapshotAck) for frame in messages)
        assert not applied
