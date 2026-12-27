"""Bounded, offline report rendering from a frozen query result. No providers, HTML or network."""

from __future__ import annotations

import csv
import json
import math
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta
from io import BytesIO, StringIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from factorix.platform.errors import AppError

MAX_BYTES = 4 * 1024 * 1024
_FONT = "FactoriX-DejaVu"
_FONT_FILE = Path(__file__).parent / "fonts" / "DejaVuSans.ttf"
_WEB_ROOT = Path(__file__).resolve().parents[5] / "web"
_WIDTH, _HEIGHT = landscape(A4)
_MARGIN = 32
_SPAN = _WIDTH - 2 * _MARGIN
_INK = "#17243B"
_ACCENT = "#155570"
_PALETTE = ("#005C80", "#BB451C", "#226843", "#7047A3", "#905416")
_KEYS = ("source_id", "origin_id", "label", "time", "unit", "quality", "metric", "value")


def _error(message: str) -> AppError:
    return AppError(422, "REPORT_RENDER_INVALID", message)


def _too_large() -> AppError:
    return AppError(422, "REPORT_ARTIFACT_TOO_LARGE", "Each report file must fit within 4 MiB.")


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, default=str)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and not math.isfinite(value):
        raise _error("Report values must be finite.")
    return str(value)


def _cell(value):
    if type(value) in (int, float):
        return value
    text = _text(value)
    # Spreadsheet clients can ignore leading whitespace, control characters or a Unicode BOM.
    leading = text.lstrip(" \t\r\n\v\f\ufeff")
    return "'" + text if text.startswith(("\t", "\r", "\n")) or leading.startswith(("=", "+", "-", "@")) else text


def _csv(template: dict, run: dict, result: dict, blocks: list[tuple[dict, dict]]) -> bytes:
    fields = {field for _, preview in blocks for row in preview["rows"] for field in row}
    base = (
        "template_id",
        "template_revision",
        "run_id",
        "run_version",
        "block_id",
        "block_title",
        "window_start",
        "window_end",
        "timezone",
        "report_status",
        "issues",
    )
    if not fields.isdisjoint(base):
        raise _error("Report row overlaps reserved metadata columns.")
    extra = sorted(fields.difference(_KEYS))
    if len(extra) > 128:
        raise _error("Too many report columns.")
    target = StringIO(newline="")
    writer = csv.writer(target, delimiter=",", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow([_cell(field) for field in (*base, *_KEYS, *extra)])
    window = result["range"]
    status = _status(run, result)
    for block, preview in blocks:
        common = (
            template["id"],
            template["revision"],
            run["id"],
            run["version"],
            block["id"],
            block["title"],
            window["from"],
            window["to"],
            window["timezone"],
            status,
            preview["issues"],
        )
        for row in preview["rows"]:
            writer.writerow([_cell(item) for item in (*common, *(row.get(field) for field in (*_KEYS, *extra)))])
            if target.tell() > MAX_BYTES:
                raise _too_large()
    encoded = target.getvalue().encode("utf-8")
    if len(encoded) > MAX_BYTES:
        raise _too_large()
    return encoded


def _status(run: dict, result: dict) -> str:
    if (
        run.get("state", run.get("status")) == "PARTIAL"
        or result.get("issues")
        or any(block.get("issues") for block in result["blocks"])
    ):
        return "PARTIAL"
    return "COMPLETED"


def _lines(value, width: float, size: float) -> list[str]:
    """Split even uninterrupted IDs. Normalize Vietnamese combining marks before measuring."""
    text = unicodedata.normalize("NFC", _text(value)).replace("\t", "    ")
    if len(text) > MAX_BYTES:
        raise _too_large()
    rows = []
    for paragraph in text.splitlines() or [""]:
        current = ""
        used = 0.0
        for char in paragraph:
            advance = pdfmetrics.stringWidth(char, _FONT, size)
            if used + advance > width and current:
                rows.append(current)
                current, used = "", 0.0
            current += char
            used += advance
        rows.append(current)
    return rows


def _format(value, decimals: int) -> str:
    if type(value) is int:
        # Fixed-point formatting of an int converts through binary64.
        return str(value) + ("." + "0" * decimals if decimals else "")
    if type(value) is float:
        return f"{value:.{decimals}f}"
    return _text(value)


def _utc(value) -> datetime:
    instant = datetime.fromisoformat(_text(value))
    if instant.tzinfo is None:
        raise _error("Chart timestamps require an offset.")
    return instant


def _alarm_row(row: dict) -> dict:
    """The journal projection records the activation instant and ACK delay, in seconds."""
    if row.get("metric") != "active_duration":
        return row
    activated = row.get("activated_at") or row["time"]
    acked = row.get("acked_at")
    if not acked and row.get("ack_seconds") is not None:
        acked = (_utc(activated) + timedelta(seconds=row["ack_seconds"])).isoformat()
    duration = row.get("duration_ms")
    if duration is None and row.get("unit") == "s" and type(row.get("value")) in (float, int):
        duration = round(row["value"] * 1000)
    return {
        **row,
        "owner": row.get("owner") or row.get("origin_id"),
        "activated_at": activated,
        "acked_at": acked,
        "duration_ms": duration,
    }


class _Report:
    def __init__(self, template: dict, run: dict, result: dict, page_count: int):
        self.output = BytesIO()
        self.canvas = Canvas(self.output, pagesize=landscape(A4), pageCompression=1, invariant=1)
        self.canvas.setTitle(template["name"])
        self.canvas.setAuthor("FactoriX")
        self.template, self.run, self.result = template, run, result
        self.total = page_count
        self.page = 0
        self.footer = next((b for b in template["blocks"] if b["kind"] == "footer"), {})
        self.status = _status(run, result)
        # The appliance serves Vite's dist. Source checkouts use the same public asset before a build.
        self.logo = next((str(path) for path in (
            _WEB_ROOT / "dist" / "factorix-logo.png", _WEB_ROOT / "public" / "factorix-logo.png",
        ) if path.is_file()), None)
        self.new_page()

    def draw(self, x: float, y: float, label: str, size=9, ink=_INK) -> None:
        self.canvas.setFillColor(colors.HexColor(ink))
        self.canvas.setFont(_FONT, size)
        self.canvas.drawString(x, y, label)

    def new_page(self) -> None:
        if self.page:
            self.canvas.showPage()
        self.page += 1
        if self.page > 300:
            raise _too_large()
        self.canvas.setStrokeColor(colors.HexColor("#BCD0D6"))
        self.canvas.line(_MARGIN, 42, _WIDTH - _MARGIN, 42)
        footer = [self.status, f"Run {self.run['id']}", f"Version {self.run['version']}"]
        if self.footer.get("show_revision", True):
            footer.append(f"Revision {self.template['revision']}")
        if self.footer.get("show_page", True):
            footer.append(f"Page {self.page} / {self.total}")
        self.draw(_MARGIN, 25, "  ·  ".join(footer), 8, "#9E3B1E" if self.status == "PARTIAL" else _ACCENT)
        self.y = _HEIGHT - _MARGIN
        if self.logo:
            self.canvas.drawImage(self.logo, _MARGIN, self.y - 5, width=78, height=20, mask="auto")
            self.draw(_MARGIN + 92, self.y, self.status, 10, _ACCENT)
        else:
            self.draw(_MARGIN, self.y, "FactoriX    /    " + self.status, 10, _ACCENT)
        self.y -= 22

    def reserve(self, height: float) -> None:
        if self.y - height < 53:
            self.new_page()

    def text(self, value, size=10, ink=_INK) -> None:
        for line in _lines(value, _SPAN, size):
            self.reserve(size + 4)
            self.draw(_MARGIN, self.y, line, size, ink)
            self.y -= size + 4

    def heading(self, title: str) -> None:
        self.reserve(50)
        self.y -= 7
        self.text(title, 14, _ACCENT)

    def overview(self) -> None:
        self.text(self.template["name"], 20)
        window = self.result["range"]
        self.text(f"{window['from']}   →   {window['to']}   ·   {window['timezone']}", 10, _ACCENT)
        creator = self.run.get("schedule_id") or self.run.get("actor_id") or self.template.get("owner_id")
        if creator:
            self.text(f"Created by  {creator}", 9)
        for name, ids in (self.run.get("scope") or self.template.get("scope") or {}).items():
            if ids:
                self.text(f"{name}:  {', '.join(map(str, ids))}", 9)
        if self.result.get("issues"):
            self.issues(self.result["issues"])

    def issues(self, issues: list[dict]) -> None:
        for issue in issues:
            source = _text(issue.get("source_id"))
            self.text(f"{issue['code']}  {source}  {issue.get('message', '')}", 9, "#9E3B1E")

    def table(self, block: dict, preview: dict) -> None:
        rows = preview["rows"]
        if not rows:
            return
        cols = ("label", "time", "metric", "value", "unit", "quality")
        widths = (0.25, 0.25, 0.16, 0.14, 0.09, 0.11)
        if block["kind"] == "alarm_table":
            cols = ("label", "severity", "owner", "activated_at", "acked_at", "cleared_at", "duration_ms")
            widths = (0.18, 0.10, 0.14, 0.17, 0.17, 0.17, 0.07)
            rows = [_alarm_row(row) for row in rows]
        if block.get("sort") in {"time_asc", "time_desc"}:
            dated = [row for row in rows if row.get("time")]
            rows = sorted(dated, key=lambda row: _utc(row["time"]), reverse=block["sort"] == "time_desc")
            rows += [row for row in preview["rows"] if not row.get("time")]
        x = [_MARGIN + _SPAN * sum(widths[:i]) for i in range(len(widths))]

        def header():
            self.reserve(32)
            self.canvas.setFillColor(colors.HexColor("#E6F1F4"))
            self.canvas.rect(_MARGIN, self.y - 6, _SPAN, 17, fill=1, stroke=0)
            for left, name in zip(x, cols):
                self.draw(left + 3, self.y, name.replace("_", " ").title(), 8, _ACCENT)
            self.y -= 17

        header()
        for row in rows:
            values = [
                _format(row.get(col), block.get("decimals", 2)) if col == "value" else row.get(col) for col in cols
            ]
            cells = [_lines(value, width * _SPAN - 7, 8) for value, width in zip(values, widths)]
            for offset in range(max(map(len, cells))):
                if self.y < 65:
                    self.new_page()
                    header()
                for left, name, lines in zip(x, cols, cells):
                    if offset < len(lines):
                        ink = "#9E3B1E" if name == "severity" and row.get("severity") in {"HIGH", "CRITICAL"} else _INK
                        self.draw(left + 3, self.y, lines[offset], 8, ink)
                self.y -= 11
            if block["kind"] == "alarm_table":
                self.text(
                    "  ·  ".join(
                        _text(row.get(key)) for key in ("source", "time", "metric", "value", "unit", "quality")
                    ),
                    8,
                )
                for event in row.get("transitions") or []:
                    self.text(f"{event.get('at')} · {event.get('transition')}", 8)
            self.canvas.line(_MARGIN, self.y + 5, _WIDTH - _MARGIN, self.y + 5)
            self.y -= 4

    def chart(self, block: dict, rows: list[dict]) -> None:
        data = [r for r in rows if type(r.get("value")) in (int, float) and r.get("quality") in ("GOOD", "UNCERTAIN")]
        if not data:
            self.text("No comparable observations.", 9, "#9E3B1E")
            return
        units = {r.get("unit") for r in data}
        if len(units) != 1:
            self.text("Mixed units. See the values below.", 9, "#9E3B1E")
            return
        self.reserve(185)
        low = min(r["value"] for r in data)
        high = max(r["value"] for r in data)
        if block["kind"] == "bar":
            low, high = min(0, low), max(0, high)
        if low == high:
            high = low + max(1, abs(low) * 0.01)
        if not math.isfinite(high - low):
            raise _error("Chart values are outside the supported numerical range.")
        left, bottom = _MARGIN + 88, self.y - 130
        width = _SPAN - 100
        self.canvas.line(left, bottom, left + width, bottom)
        self.canvas.line(left, bottom, left, bottom + 120)
        self.draw(_MARGIN, bottom + 114, _format(high, block["decimals"]), 8, _ACCENT)
        self.draw(_MARGIN, bottom, _format(low, block["decimals"]), 8, _ACCENT)
        self.draw(_MARGIN, bottom + 60, _text(next(iter(units))), 8, _ACCENT)

        def y(value):
            return bottom + 120 * ((value - low) / (high - low))

        if block["kind"] == "bar":
            step = width / len(data)
            for index, row in enumerate(data):
                self.canvas.setFillColor(colors.HexColor(_PALETTE[index % len(_PALETTE)]))
                self.canvas.rect(left + index * step, y(0), step * 0.8, y(row["value"]) - y(0), fill=1, stroke=0)
            self.draw(left, bottom - 12, "Source order follows the table below.", 8)
        else:
            start, end = (_utc(self.result["range"][key]) for key in ("from", "to"))
            duration = (end - start).total_seconds()
            if duration <= 0:
                raise _error("Invalid chart time window.")
            visible = {id(row) for row in data}
            grouped = defaultdict(list)
            for row in rows:
                if row.get("time"):
                    grouped[(row.get("origin_id"), row.get("source_id"))].append(row)
            max_gap = {str(binding["source_id"]): binding.get("max_gap_ms") for binding in block.get("bindings", [])}
            for index, ((_, source), points) in enumerate(grouped.items()):
                self.canvas.setStrokeColor(colors.HexColor(_PALETTE[index % len(_PALETTE)]))
                previous = None
                for row in sorted(points, key=lambda item: _utc(item["time"])):
                    instant = _utc(row["time"])
                    if id(row) not in visible or not start <= instant < end:
                        previous = None
                        continue
                    x = left + width * (instant - start).total_seconds() / duration
                    current = (x, y(row["value"]))
                    gap = max_gap.get(str(source))
                    if previous and gap and (instant - previous[0]).total_seconds() * 1000 <= gap:
                        self.canvas.line(*previous[1], *current)
                    else:
                        self.canvas.circle(*current, 1.5, stroke=1, fill=0)
                    previous = (instant, current)
            self.draw(left, bottom - 12, start.isoformat(), 8)
            self.draw(left + width - 170, bottom - 12, end.isoformat(), 8)
        self.y = bottom - 25

    def render(self, blocks: list[tuple[dict, dict]]) -> bytes:
        self.overview()
        for block, preview in blocks:
            kind = block["kind"]
            if kind == "footer":
                continue
            self.heading(block["title"])
            if kind == "header":
                if block.get("logo_id"):
                    raise _error("No approved company logo is configured for this installation.")
                self.text(block.get("company", ""), 12)
            elif kind == "text":
                self.text(block["text"])
            coverage = preview.get("coverage")
            if coverage:
                self.text(
                    "Coverage  ·  "
                    + "  ·  ".join(
                        f"{key}: {_text(value) if value is not None else 'Unknown'}" for key, value in coverage.items()
                    ),
                    9,
                    _ACCENT,
                )
            for source in preview.get("sources", []):
                if source.get("kind") in {"signal", "model_field"}:
                    bounds = source.get("extrema") or {}
                    self.text(
                        f"Source {source.get('label')} ({source['source_id']}) · {source.get('mode')}"
                        f" · revision {source.get('schema_revision')}"
                        f" · epoch {source.get('epoch')} · {source.get('method')} / {source.get('interpolation')}"
                        f" · quality {source.get('quality_policy')} · max gap {source.get('max_gap_ms')} ms"
                        f" · min {_text(bounds.get('min')) or 'Unknown'} / max {_text(bounds.get('max')) or 'Unknown'}"
                        f" {source.get('unit') or ''}", 8, _ACCENT,
                    )
            self.issues(preview.get("issues", []))
            if kind in {"bar", "trend"}:
                self.chart(block, preview["rows"])
            if kind in {"table", "alarm_table", "trend", "bar", "kpi"}:
                if not preview["rows"]:
                    self.text("No observations.", 9, "#9E3B1E")
                self.table(block, preview)
        self.canvas.save()
        data = self.output.getvalue()
        if len(data) > MAX_BYTES:
            raise _too_large()
        return data


def render(template: dict, run: dict, result: dict) -> dict[str, bytes]:
    """Build both artifacts or fail the job. Never render a sample as a published report."""
    if result.get("sample") is not False:
        raise _error("Only a full report can be published.")
    previews = {str(block["block_id"]): block for block in result["blocks"]}
    if len(previews) != len(result["blocks"]):
        raise _error("Duplicate report block.")
    blocks = []
    for block in template["blocks"]:
        preview = previews.pop(str(block["id"]), None)
        if preview is None:
            if block["kind"] not in {"header", "text", "footer"}:
                raise _error("Missing result for a report block.")
            preview = {"rows": [], "issues": []}
        blocks.append((block, preview))
    if previews:
        raise _error("Result includes an unknown block.")
    data = _csv(template, run, result, blocks)
    if _FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(_FONT, str(_FONT_FILE)))
    layout = _Report(template, run, result, 0)
    layout.render(blocks)
    output = _Report(template, run, result, layout.page)
    pdf = output.render(blocks)
    return {"pdf": pdf, "csv": data}
