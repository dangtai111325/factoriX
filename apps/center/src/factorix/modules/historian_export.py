"""Bounded synchronous export encoding for the existing PostgreSQL TEXT artifact."""

from __future__ import annotations

from datetime import datetime
from heapq import merge
from io import BytesIO
import json
from typing import Any

from factorix.domain.csv_safe import csv_row
from factorix.modules.historian_sources import _utc
from factorix.modules.history_budget import MAX_BYTES, MAX_ROWS, MAX_SERIES
from factorix.platform.errors import AppError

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
    """Encode one format only. Hold bounded encoded pages and merge by exact timestamp, then series."""

    def __init__(self, fmt: str, labels: dict[str, str]):
        self.fmt = fmt
        self.labels = labels
        self.count = 0
        self._bytes = 0
        self._pages: list[list[tuple[datetime, int, bytes]]] = []

    def _add_bytes(self, size: int) -> None:
        self._bytes += size
        if self._bytes > MAX_EXPORT_BYTES:
            raise too_large()

    def add_page(self, series_list: list[dict[str, Any]]) -> None:
        page: list[tuple[datetime, int, bytes]] = []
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
                page.append((stamp, index, encoded))
        if page:
            page.sort(key=lambda r: r[:2])
            self._pages.append(page)

    def finish(self, metadata: dict[str, Any]) -> tuple[str, int]:
        if self.fmt == "json":
            start = _json(metadata)[:-1] + b',"rows":['
            end = b"]}"
        else:
            start = (csv_row(_HEADER) + "\r\n").encode("utf-8")
            end = b""
        self._add_bytes(len(start) + len(end))
        output = BytesIO()
        output.write(start)
        for pos, (_, _, record) in enumerate(merge(*self._pages, key=lambda r: r[:2])):
            if self.fmt == "json" and pos:
                output.write(b",")
            output.write(record)
        output.write(end)
        self._pages.clear()
        return output.getvalue().decode("utf-8"), self._bytes
