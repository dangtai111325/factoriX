"""Export success requires every authorized page to fit the synchronous row and byte limits."""

import asyncio
import csv
import io
import json
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Request, Response
import pytest

from factorix.modules import historian_export as output
from factorix.modules import historian_service as history
from factorix.platform.errors import AppError
from factorix.transport.http.routers.storage import historian as routes
from factorix.transport.http.routers.storage.context import build_context


def _point(n):
    return {"value": n, "ts": f"2026-12-28T00:00:00.12345{n}Z", "quality": "GOOD", "record_kind": "RAW_OPERATIONAL"}


def _page(a, b, cursor=None, epoch=3):
    return {"mode": "operational", "start": "start", "end": "end", "next_cursor": cursor, "series_list": [
        {"series_key": "a", "display_name": "Máy A", "points": [_point(i) for i in a], "data_epoch": epoch,
         "next_cursor": cursor, "truncated": bool(cursor)},
        {"series_key": "b", "display_name": "Máy B", "points": [_point(i) for i in b]},
    ]}


@pytest.fixture
def sink(monkeypatch):
    persist = AsyncMock()
    monkeypatch.setattr(history, "_active_epoch", AsyncMock(return_value=2))
    monkeypatch.setattr(history, "execute", persist)
    return persist


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["json", "csv"])
async def test_export_sorts_pages_across_sources_and_keeps_exact_cap(monkeypatch, sink, fmt):
    calls = []
    pages = [_page([1, 2], [7], "page2"), _page([3], [])]

    async def read(_db, _tid, payload, **_kwargs):
        calls.append(dict(payload))
        return pages[len(calls) - 1]

    monkeypatch.setattr(history, "query_historian", read)
    monkeypatch.setattr(output, "MAX_EXPORT_ROWS", 4)
    if fmt == "json":
        monkeypatch.setattr(output, "csv_row", lambda *_args: pytest.fail("JSON must not allocate CSV"))
    job = await history.create_export_job(None, uuid4(), uuid4(), {
        "format": fmt, "range": "24h", "cursor": "stale", "compare_offset": "7d",
    })
    assert job["row_count"] == 4 and job["truncated_series"] == []
    assert "range" not in calls[0] and "cursor" not in calls[0] and "compare_offset" not in calls[0]
    assert calls[1] == {**calls[0], "cursor": "page2"}
    blob = sink.await_args.args[2]["csv_text"]
    assert len(blob.encode("utf-8")) == job["byte_size"]
    rows = json.loads(blob)["rows"] if fmt == "json" else list(csv.DictReader(io.StringIO(blob)))
    assert [int(r["value"]) for r in rows] == [1, 2, 3, 7]
    assert all(not r.get("data_epoch") for r in rows)  # never borrow the Center's active epoch


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["rows", "bytes", "cursor", "epoch", "refs", "error", "cancelled"])
async def test_no_partial_artifact_on_overflow_or_interrupted_page(monkeypatch, sink, case):
    pages = [_page([1], [], "page2"), _page([2], [])]
    if case == "rows":
        monkeypatch.setattr(output, "MAX_EXPORT_ROWS", 1)
    if case == "bytes":
        monkeypatch.setattr(output, "MAX_EXPORT_BYTES", 120)
    if case == "cursor":
        pages[1]["next_cursor"] = "page2"
    if case == "epoch":
        pages[1]["series_list"][0]["data_epoch"] = 4
    if case == "error":
        pages[1]["series_list"][0]["status"] = "ERROR"

    async def read(_db, _tid, payload, *, _export_refs, **_kwargs):
        if "cursor" in payload:
            if case == "cancelled":
                raise asyncio.CancelledError()
            if case == "refs":
                _export_refs.add("changed")
        return pages.pop(0)

    monkeypatch.setattr(history, "query_historian", read)
    with pytest.raises(asyncio.CancelledError if case == "cancelled" else AppError) as exc:
        await history.create_export_job(None, uuid4(), uuid4(), {"format": "json"})
    if case != "cancelled":
        code = {"rows": "HISTORY_TOO_LARGE", "bytes": "HISTORY_TOO_LARGE", "error": "HISTORY_UNAVAILABLE"}
        assert exc.value.code == code.get(case, "HISTORY_CHANGED")
    sink.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["before_first_page", "after_page", "after_encoding", "after_insert"])
async def test_cancel_boundary_stops_work_before_the_next_phase(monkeypatch, sink, cut):
    state = "before_first_page"

    def check():
        if cut == state:
            raise AppError(499, "EXPORT_CANCELLED", "Disconnected")

    async def read(*args, **kwargs):
        nonlocal state
        state = "after_page"
        return _page([1], [], "page2" if cut == "after_page" else None)

    original = output.ExportBuffer.finish

    def finish(buffer, metadata):
        nonlocal state
        state = "after_encoding"
        return original(buffer, metadata)

    async def persist(*args):
        nonlocal state
        state = "after_insert"

    sink.side_effect = persist
    monkeypatch.setattr(history, "query_historian", AsyncMock(side_effect=read))
    monkeypatch.setattr(output.ExportBuffer, "finish", finish)
    with pytest.raises(AppError) as exc:
        await history.create_export_job(None, uuid4(), uuid4(), {}, checkpoint=check)
    assert exc.value.code == "EXPORT_CANCELLED"
    assert history.query_historian.await_count == int(cut != "before_first_page")
    assert sink.await_count == int(cut == "after_insert")


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("phase", ["second_page", "insert", "simultaneous"])
async def test_asgi_disconnect_joins_active_export_before_session_rollback(monkeypatch, sink, retry, phase):
    """HTTP middleware wraps receive. A task cancellation injected directly into a mock misses this path."""
    tenant, actor, job_id = uuid4(), uuid4(), uuid4()
    abort = asyncio.Event()
    events = []
    app = FastAPI()

    @app.middleware("http")
    async def context(request, call_next):
        return await call_next(request)

    @app.exception_handler(AppError)
    async def error(request, exc):
        events.append((exc.status, exc.code))
        return Response(status_code=exc.status)

    async def principal():
        return {"tenant_id": tenant, "admin_id": actor}

    async def db():
        try:
            yield None
        except BaseException:
            events.append("rollback")
            raise
        else:
            events.append("commit")

    router = APIRouter()
    routes.register(router, build_context(admin=principal, db_session=db, td_client=object()))
    app.include_router(router)

    async def blocked(*args):
        abort.set()
        if phase == "simultaneous":
            events.append("joined")
            return
        try:
            await asyncio.Event().wait()
        finally:
            events.append("joined")

    async def read(_session, _tenant, payload, **kwargs):
        events.append(payload.get("cursor", "page1"))
        if "cursor" not in payload:
            return _page([1], [], "page2")
        if phase == "second_page":
            await blocked()
        return _page([2], [])

    monkeypatch.setattr(history, "query_historian", read)
    monkeypatch.setattr(history, "get_export_job", AsyncMock(return_value={"query_spec": {"format": "csv"}}))
    if phase != "second_page":
        sink.side_effect = blocked
    posted = False

    async def receive():
        nonlocal posted
        if not posted:
            posted = True
            return {"type": "http.request", "body": b"" if retry else b"{}", "more_body": False}
        await abort.wait()
        return {"type": "http.disconnect"}

    path = "/api/v1/historian/exports" + (f"/{job_id}/retry" if retry else "")
    scope = {"type": "http", "method": "POST", "scheme": "http", "path": path, "query_string": b"",
             "headers": [(b"content-type", b"application/json")], "http_version": "1.1"}
    await asyncio.wait_for(app(scope, receive, AsyncMock()), timeout=3)
    assert events == ["page1", "page2", "joined", "rollback", (499, "EXPORT_CANCELLED")]
    assert sink.await_count == int(phase != "second_page")


@pytest.mark.asyncio
async def test_no_implicit_admin_when_the_actor_is_missing(sink):
    tenant, job = uuid4(), uuid4()
    for operation, args in [
        (history.create_export_job, (None, {})),
        (history.retry_export_job, (None, job)),
        (history.cancel_export_job, (None, job)),
        (history.cancel_export_job, (job,)),
    ]:
        with pytest.raises(AppError) as denied:
            await operation(None, tenant, *args)
        assert denied.value.status == 403 and denied.value.code == "EXPORT_ACTOR_REQUIRED"
    sink.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before", "simultaneous", "connected"])
async def test_export_completion_race_and_connected_cleanup(phase):
    disconnected = asyncio.Event()
    if phase == "before":
        disconnected.set()

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    operations = []

    async def work(checkpoint):
        operations.append("started")
        if phase == "simultaneous":
            disconnected.set()
        return {"status": "COMPLETED"}

    request = Request({"type": "http"}, receive=receive)
    result = asyncio.wait_for(routes._while_connected(request, work), timeout=2)
    if phase == "connected":
        assert await result == {"status": "COMPLETED"}
    else:
        with pytest.raises(AppError) as exc:
            await result
        assert exc.value.code == "EXPORT_CANCELLED"
    assert operations == ([] if phase == "before" else ["started"])


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_streaming_download_releases_workspace_after_last_block_or_disconnect(disconnect):
    data = b"x" * (output.CHUNK_BYTES + 17)
    staged = output.DownloadFile(len(data))
    staged.file.write(data)
    staged.file.seek(0)
    response = routes._ExportResponse(staged, {"Cache-Control": "no-store"})
    received = []

    async def send(message):
        if message["type"] == "http.response.body":
            received.append(message["body"])
            if disconnect:
                raise asyncio.CancelledError()

    async def receive():
        await asyncio.Event().wait()

    if disconnect:
        with pytest.raises(asyncio.CancelledError):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert len(received) == 1
    else:
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert b"".join(received) == data
    assert response.headers["content-length"] == str(len(data))
    assert staged.file.closed
