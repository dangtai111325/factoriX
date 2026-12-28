"""Page-wise export encoding and streaming into the existing PostgreSQL TEXT artifact."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
import csv
from datetime import datetime
from heapq import merge
from io import StringIO
import json
from tempfile import TemporaryFile
from typing import Any, BinaryIO, TypeVar
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.domain.csv_safe import csv_row
from factorix.modules.historian_sources import _utc
from factorix.modules.history_budget import MAX_BYTES, MAX_ROWS, MAX_SERIES
from factorix.platform.errors import AppError

STREAM_AFTER_BYTES = MAX_BYTES
CHUNK_BYTES = 128 * 1024
_T = TypeVar("_T")
# File offsets refer only to a private, unnamed temporary file for this request.
_Record = bytes | tuple[int, int]

MAX_EXPORT_ROWS = MAX_ROWS * MAX_SERIES
MAX_EXPORT_BYTES = MAX_BYTES * 32
_HEADER = [
    "timestamp", "signal_id", "signal_key", "value", "quality", "unit", "source_time",
    "reason_code", "record_kind", "virtual", "event_uid", "data_epoch",
]


def too_large() -> AppError:
    return AppError(
        422, "HISTORY_TOO_LARGE",
        f"Export limit is {MAX_EXPORT_ROWS:,} samples and {MAX_EXPORT_BYTES // MAX_BYTES} MiB. "
        "Select fewer series or split a day into shorter windows, for example one hour each.",
    )


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False, separators=(",", ":")).encode("utf-8")


class ExportBuffer:
    """Keep at most one MiB of payload plus bounded sort keys. Spill larger records as they arrive."""

    def __init__(self, fmt: str, labels: dict[str, str]):
        self.fmt = fmt
        self.labels = labels
        self.count = 0
        self._bytes = 0
        self._pages: list[list[tuple[datetime, int, _Record]]] = []
        self._spill: BinaryIO | None = None

    def close(self) -> None:
        if self._spill is not None:
            self._spill.close()
        self._pages.clear()

    def _store(self, value: bytes) -> _Record:
        if self._bytes <= STREAM_AFTER_BYTES:
            return value
        if self._spill is None:
            self._spill = TemporaryFile(mode="w+b")
        offset = self._spill.tell()
        self._spill.write(value)
        return offset, len(value)

    def _read(self, record: _Record) -> bytes:
        if isinstance(record, bytes):
            return record
        offset, length = record
        if self._spill is None:
            raise OSError("Missing export workspace")
        self._spill.seek(offset)
        data = self._spill.read(length)
        if len(data) != length:
            raise OSError("Incomplete export workspace")
        return data

    def _add_bytes(self, size: int) -> None:
        self._bytes += size
        if self._bytes > MAX_EXPORT_BYTES:
            raise too_large()

    def add_page(self, series_list: list[dict[str, Any]]) -> None:
        page: list[tuple[datetime, int, _Record]] = []
        for index, series in enumerate(series_list):
            key = series["series_key"]
            name = series["display_name"]
            if not series.get("resource_name") and name == key:
                name = self.labels.get(key, name)
            unit = series.get("unit")
            for point in series["points"]:
                stamp = _utc(point.get("ts"))
                if stamp is None:
                    raise AppError(422, "INVALID_EXPORT_TIME", "A selected sample has no valid timestamp.")
                if self.count >= MAX_EXPORT_ROWS:
                    raise too_large()
                if self.fmt == "json":
                    row = {k: point.get(k) for k in ("ts", "value", "quality", "record_kind", "source_time", "reason_code")}
                    row.update(series_key=key, signal_key=name, unit=unit)
                    for field in ("event_uid", "data_epoch"):
                        if point.get(field) is not None:
                            row[field] = point[field]
                    encoded = _json(row)
                    self._add_bytes(len(encoded) + int(self.count > 0))
                else:
                    # Never substitute the Center's active epoch for an unknown source epoch.
                    text = csv_row([
                        point.get("acquired_at") or point["ts"], key, name or "", point.get("value"),
                        point.get("quality"), unit or "", point.get("source_time") or "", point.get("reason_code") or "",
                        point.get("record_kind") or "RAW_OPERATIONAL", "true" if point.get("virtual") else "false",
                        point.get("event_uid") or "", point.get("data_epoch"),
                    ])
                    encoded = (text + "\r\n").encode("utf-8")
                    self._add_bytes(len(encoded))
                self.count += 1
                page.append((stamp, index, self._store(encoded)))
        if page:
            page.sort(key=lambda r: r[:2])
            self._pages.append(page)

    def finish(self, metadata: dict[str, Any]) -> tuple[str | Iterator[bytes], int]:
        if self.fmt == "json":
            start = _json(metadata)[:-1] + b',"rows":['
            end = b"]}"
        else:
            start = (csv_row(_HEADER) + "\r\n").encode("utf-8")
            end = b""
        self._add_bytes(len(start) + len(end))
        chunks = self._chunks(start, end)
        if self._bytes > STREAM_AFTER_BYTES:
            return chunks, self._bytes
        return b"".join(chunks).decode("utf-8"), self._bytes

    def _chunks(self, start: bytes, end: bytes) -> Iterator[bytes]:
        output = bytearray(start)
        for pos, (_, _, record) in enumerate(merge(*self._pages, key=lambda r: r[:2])):
            data = self._read(record)
            if self.fmt == "json" and pos:
                output.extend(b",")
            for offset in range(0, len(data), CHUNK_BYTES):
                output.extend(data[offset:offset + CHUNK_BYTES])
                if len(output) >= CHUNK_BYTES:
                    yield bytes(output)
                    output.clear()
        output.extend(end)
        if output:
            yield bytes(output)


async def in_worker(operation: Callable[..., _T], *args: Any) -> _T:
    """Join a bounded CPU/file step before a cancelled request releases its workspace."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise
    except OSError as exc:
        raise AppError(503, "EXPORT_WORKSPACE_UNAVAILABLE", "Temporary export space is unavailable. Try a smaller window.") from exc


async def stream_insert(
    session: AsyncSession, values: dict[str, Any], chunks: Iterator[bytes], checkpoint: Callable[[], None],
) -> None:
    """COPY one quoted row in the active asyncpg transaction. No extra table or role grants."""
    columns = (
        "id", "tenant_id", "requested_by", "query_json", "status", "row_count", "format", "output_ref",
        "file_name", "byte_size", "expires_at", "started_at", "completed_at", "data_epoch", "created_at",
    )
    row = {**values, "requested_by": values["actor_id"], "started_at": values["now"],
           "completed_at": values["now"], "data_epoch": values["epoch"]}
    prefix = StringIO(newline="")
    csv.writer(prefix, quoting=csv.QUOTE_ALL, lineterminator="").writerow(row[k] for k in columns)

    async def records() -> AsyncIterator[bytes]:
        yield prefix.getvalue().encode("utf-8") + b',"'
        copied = 0
        while True:
            checkpoint()
            block = await in_worker(next, chunks, None)
            if block is None:
                break
            copied += len(block)
            yield block.replace(b'"', b'""')
        if copied != values["byte_size"]:
            raise AppError(503, "EXPORT_INCOMPLETE", "The export size changed. Run the export again.")
        checkpoint()
        yield b'"\n'

    connection = await session.connection()
    raw = await connection.get_raw_connection()
    result = await raw.driver_connection.copy_to_table(
        "export_jobs", columns=(*columns, "csv_text"), source=records(), format="csv", encoding="UTF8",
    )
    if result != "COPY 1":
        raise AppError(503, "EXPORT_INCOMPLETE", "The export was not saved. Run the export again.")


class DownloadFile:
    """Read large artifacts in bounded blocks before releasing the request-scoped DB session."""

    def __init__(self, size: int) -> None:
        self.file = TemporaryFile(mode="w+b")
        self.size = size

    async def blocks(self) -> AsyncIterator[bytes]:
        while block := await in_worker(self.file.read, CHUNK_BYTES):
            yield block

    def close(self) -> None:
        self.file.close()


async def stage_download(session: AsyncSession, tenant: UUID, job: UUID, size: int) -> DownloadFile:
    # Detoast and convert once. BYTEA slices can cross UTF-8 code point boundaries.
    # Materialize before serving so a slow client cannot occupy a database slot.
    if size > MAX_EXPORT_BYTES:
        raise too_large()
    stream = await session.stream(text("""
        WITH artifact AS MATERIALIZED (
            SELECT convert_to(csv_text, 'UTF8') AS data FROM export_jobs
            WHERE tenant_id=:tid AND id=:job AND status IN ('COMPLETED','READY')
              AND (expires_at IS NULL OR expires_at > now()) AND octet_length(csv_text)=:size
        )
        SELECT substring(data FROM pos FOR CAST(:chunk AS integer)) FROM artifact
        CROSS JOIN LATERAL generate_series(1, octet_length(data), CAST(:chunk AS integer)) AS seq(pos)
        ORDER BY pos
    """).execution_options(yield_per=2), {"tid": tenant, "job": job, "chunk": CHUNK_BYTES, "size": size})
    result = None
    try:
        result = DownloadFile(size)
        async for block in stream.scalars():
            await in_worker(result.file.write, block)
        if result.file.tell() != size:
            raise AppError(409, "EXPORT_CHANGED", "The file changed or expired. Refresh the export list.")
        await in_worker(result.file.seek, 0)
        return result
    except OSError as exc:
        if result is not None:
            result.close()
        raise AppError(503, "EXPORT_WORKSPACE_UNAVAILABLE", "Temporary download space is unavailable. Try again later.") from exc
    except BaseException:
        if result is not None:
            result.close()
        raise
    finally:
        await stream.close()
