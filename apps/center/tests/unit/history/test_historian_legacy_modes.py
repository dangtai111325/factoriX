"""Recorded/reconstructed signal paging in ``_legacy_mode_points``.

The Historian's Recorded tab used to read a window from its **start** and stop at ``max_points``, so a
24 h window on a 1 Hz series showed only its first ~25 minutes: the chart looked as if the series had
stopped a day ago. ``recorded`` now asks the repository for the newest rows of the window and says so
when the page is capped; ``reconstructed`` keeps the chronological walk it needs for a step-hold
timeline.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.modules import historian_service as HS
from factorix.modules.historian_sources import SeriesSource
from factorix.modules.providers import HistoricalPage, HistoricalPoint

TENANT = uuid4()
SIGNAL = uuid4()
START = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
END = START + timedelta(hours=24)


def _source() -> SeriesSource:
    return SeriesSource("signal", f"sig:{SIGNAL}", label="Ambient temp", signal_id=SIGNAL,
                        value_type="float", unit="Cel")


def _point(offset_min: int, value: float) -> HistoricalPoint:
    ts = START + timedelta(minutes=offset_min)
    return HistoricalPoint(
        id=f"p{offset_min}",
        event_uid=f"e{offset_min}",
        signal_id=SIGNAL,
        event_time=ts,
        received_time=ts,
        source_time=ts,
        value_type="float",
        value=value,
        unit="Cel",
        quality="GOOD",
        reason_code=None,
        origin="tdengine",
        config_revision=1,
        record_kind="MANAGED_RECORDED",
    )


async def _run(mode: str, pages: list[HistoricalPage], max_points: int) -> tuple[dict, AsyncMock]:
    provider = AsyncMock()
    provider.query_raw = AsyncMock(side_effect=pages)
    result = await HS._legacy_mode_points(
        provider, None, TENANT, _source(), START, END, mode, max_points, None, 1,  # type: ignore[arg-type]
    )
    return result, provider


@pytest.mark.asyncio
async def test_recorded_reads_the_newest_rows_and_says_so() -> None:
    newest = [_point(23 * 60, 30.1), _point(23 * 60 + 1, 30.2)]
    page = HistoricalPage(
        items=newest,
        next_cursor=None,
        coverage_notes=["Showing the most recent 2 rows of the window."],  # repository wording
    )
    result, provider = await _run("recorded", [page], 2)

    kwargs = provider.query_raw.await_args.kwargs
    assert kwargs["order"] == "newest"
    assert kwargs["limit"] == 2
    assert "cursor" not in kwargs
    # No forward cursor: "newest" is a single page, the operator narrows the range for older rows.
    assert result["next_cursor"] is None
    assert [p["value"] for p in result["points"]] == [30.1, 30.2]
    assert result["total"] == 2
    recent = [n for n in result["notes"] if n.startswith("Showing the most recent ")]
    assert len(recent) == 1  # the repository's near-duplicate note is dropped
    assert "most recent 2 stored rows" in recent[0]


@pytest.mark.asyncio
async def test_recorded_page_not_capped_has_no_truncation_note() -> None:
    rows = [_point(10, 29.5), _point(11, 29.6)]
    result, _ = await _run("recorded", [HistoricalPage(items=rows, next_cursor=None)], 1500)

    assert result["total"] == 2
    assert not any("most recent" in n for n in result["notes"])


@pytest.mark.asyncio
async def test_reconstructed_still_walks_forward_with_a_cursor() -> None:
    first = HistoricalPage(items=[_point(0, 20.0)], next_cursor="c1")
    second = HistoricalPage(items=[_point(30, 21.0)], next_cursor=None)
    result, provider = await _run("reconstructed", [first, second], 1500)

    assert provider.query_raw.await_count == 2
    assert provider.query_raw.await_args_list[1].kwargs["cursor"] == "c1"
    assert all("order" not in call.kwargs for call in provider.query_raw.await_args_list)
    assert [p["value"] for p in result["points"]] == [20.0, 21.0]
    assert result["next_cursor"] is None
