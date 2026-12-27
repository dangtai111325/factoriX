"""Fixture data only. Check offline Unicode output, repeated table headers and exact CSV values."""

import csv
from io import StringIO
from uuid import uuid4

import pytest

from factorix.application.reports import render
from factorix.platform.errors import AppError


def fixture():
    header, note, kpi, trend, bar, table, alarms, footer = [str(uuid4()) for _ in range(8)]
    start, end = "2026-12-24T15:00:00Z", "2026-12-24T23:00:00Z"
    source, origin = str(uuid4()), str(uuid4())
    name = "Báo cáo sản xuất – Khu vực thử nghiệm"
    unit = "m³/h"
    template = {
        "name": name,
        "id": str(uuid4()),
        "revision": 4,
        "owner_id": str(uuid4()),
        "blocks": [
            {"id": header, "kind": "header", "title": "Thông tin", "company": "Công ty An Phú"},
            {"id": note, "kind": "text", "title": "Ghi chú", "text": "Nhiệt độ °C · Năng lượng kWh/t"},
            {"id": kpi, "kind": "kpi", "title": "Lưu lượng", "decimals": 2},
            {
                "id": trend,
                "kind": "trend",
                "title": "Xu hướng",
                "decimals": 2,
                "bindings": [{"source_id": source, "max_gap_ms": 60000}],
            },
            {"id": bar, "kind": "bar", "title": "Sản lượng", "decimals": 2},
            {"id": table, "kind": "table", "title": "Dữ liệu", "sort": "time_asc", "decimals": 2},
            {"id": alarms, "kind": "alarm_table", "title": "Cảnh báo"},
            {"id": footer, "kind": "footer", "title": "Cuối trang", "show_revision": True, "show_page": True},
        ],
    }
    row = {
        "source_id": source,
        "origin_id": origin,
        "time": start,
        "unit": unit,
        "label": "Thiết bị số 01",
        "value": -15.12345,
        "quality": "GOOD",
        "metric": "sample_mean",
    }
    rows = [{**row, "label": f"Thiết bị số {i:03d}"} for i in range(100)]
    rows[0].update(label='=1+2, "test"\nTên nguồn', comment=" @formula")
    rows[-1].update(label="Dữ liệu cuối cùng")
    issues = [{"code": "MISSING_SOURCE", "message": "Thiếu dữ liệu", "source_id": source, "block_id": table}]
    blocks = [
        {"block_id": kpi, "rows": [row], "issues": [], "coverage": {"valid_sources": 1, "time_fraction": 0.7}},
        {
            "block_id": trend,
            "rows": [
                row,
                {**row, "time": "2026-12-24T15:01:00Z", "quality": "BAD", "value": None},
                {**row, "time": "2026-12-24T15:02:00Z", "value": 20},
            ],
            "issues": [],
        },
        {"block_id": bar, "rows": [row, {**row, "value": 14}], "issues": []},
        {"block_id": table, "rows": rows, "issues": issues},
        {
            "block_id": alarms,
            "rows": [
                {
                    **row,
                    "severity": "CRITICAL",
                    "owner": "Node Alpha",
                    "duration_ms": 500,
                    "activated_at": start,
                    "acked_at": start,
                    "cleared_at": end,
                }
            ],
            "issues": [],
        },
    ]
    result = {
        "sample": False,
        "range": {"from": start, "to": end, "timezone": "Asia/Ho_Chi_Minh"},
        "blocks": blocks,
        "issues": issues,
    }
    return template, {"id": str(uuid4()), "version": 2}, result


def test_frozen_report_and_csv_injection_protection():
    template, run, result = fixture()
    data = render.render(template, run, result)
    assert data == render.render(template, run, result)
    assert set(data) == {"pdf", "csv"}
    assert data["pdf"].startswith(b"%PDF-") and b"/FontFile2" in data["pdf"]
    rows = list(csv.DictReader(StringIO(data["csv"].decode("utf-8"), newline="")))
    assert len(rows) == 107
    assert rows[0]["value"] == "-15.12345" and rows[0]["unit"] == "m³/h"
    assert rows[6]["label"] == '\'=1+2, "test"\nTên nguồn'
    assert rows[6]["comment"] == "' @formula"
    assert rows[6]["report_status"] == "PARTIAL"
    assert rows[0]["template_revision"] == "4" and rows[0]["run_version"] == "2"
    assert rows[0]["origin_id"] and rows[0]["source_id"] and rows[0]["time"]


def test_rejects_sample_unknown_blocks_and_oversized_artifacts(monkeypatch):
    template, run, result = fixture()
    for preview in ({**result, "sample": True}, {**result, "blocks": []}):
        with pytest.raises(AppError):
            render.render(template, run, preview)
    monkeypatch.setattr(render, "MAX_BYTES", 500)
    with pytest.raises(AppError) as exc:
        render.render(template, run, result)
    assert exc.value.code == "REPORT_ARTIFACT_TOO_LARGE"


def test_report_exact_int64_and_text_formatting():
    for value in (2**53 + 1, 2**63 - 1, -(2**63)):
        assert render._format(value, 0) == str(value)
        assert render._format(value, 2) == str(value) + ".00"
    assert render._format("0012", 2) == "0012"


def test_pdf_contains_original_counter_digits_and_text_codes():
    from io import BytesIO
    pypdf = pytest.importorskip("pypdf")
    template, run, result = fixture()
    rows = result["blocks"][0]["rows"]
    rows[:] = [{**rows[0], "value": value} for value in (9007199254740993, "0012")]
    pdf = pypdf.PdfReader(BytesIO(render.render(template, run, result)["pdf"]))
    content = "".join(page.extract_text() for page in pdf.pages)
    assert "9007199254740993.00" in content and "0012" in content


def test_vietnamese_extraction_and_page_numbers():
    pypdf = pytest.importorskip("pypdf")
    from io import BytesIO

    template, run, result = fixture()
    data = render.render(template, run, result)
    reader = pypdf.PdfReader(BytesIO(data["pdf"]))
    assert len(reader.pages) >= 3
    pages = [page.extract_text() for page in reader.pages]
    assert any("Báo cáo sản xuất – Khu vực thử nghiệm" in page for page in pages)
    assert any("Nhiệt độ °C · Năng lượng kWh/t" in page for page in pages)
    assert any("m³/h" in page for page in pages)
    assert any("Dữ liệu cuối cùng" in page for page in pages)
    assert any("CRITICAL" in page for page in pages)
    assert sum("Label" in page and "Quality" in page for page in pages) >= 2
    for page in reader.pages:
        assert len(page.images) == 1
        assert page.images[0].image.size == (779, 200)
    for index, page in enumerate(pages, 1):
        assert f"Page {index} / {len(pages)}" in page and "PARTIAL" in page


def test_alarm_table_uses_current_journal_projection():
    row = {
        "origin_id": str(uuid4()), "time": "2026-12-24T15:00:00Z", "ack_seconds": 12,
        "metric": "active_duration", "value": 12.5, "unit": "s", "cleared_at": None,
    }
    result = render._alarm_row(row)
    assert result["activated_at"] == row["time"] and result["owner"] == row["origin_id"]
    assert result["acked_at"] == "2026-12-24T15:00:12+00:00" and result["duration_ms"] == 12500
    assert render._alarm_row({**row, "ack_seconds": None})["acked_at"] is None
    assert "acked_at" not in row


def test_report_rejects_unapproved_logo_and_wraps_long_vietnamese_text():
    template, run, result = fixture()
    template["blocks"][0]["logo_id"] = str(uuid4())
    with pytest.raises(AppError):
        render.render(template, run, result)
    template["blocks"][0]["logo_id"] = None
    original = "Đườngốngnướcđặcbiệt" * 8
    template["blocks"][1]["text"] = original
    data = render.render(template, run, result)
    import unicodedata
    from reportlab.pdfbase import pdfmetrics
    lines = render._lines(original, 150, 10)
    assert len(lines) > 1 and "".join(lines) == unicodedata.normalize("NFC", original)
    assert all(pdfmetrics.stringWidth(s, render._FONT, 10) <= 150 for s in lines)
    assert b"/Subtype /Image" in data["pdf"]
