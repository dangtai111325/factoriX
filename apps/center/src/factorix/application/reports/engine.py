"""Bounded historical reads shared by Preview and Generate. No Latest fallback."""

from __future__ import annotations

from datetime import datetime, timedelta
from math import ceil

from factorix.application.alarms import views as alarm_views
from factorix.application.data_api.history import _points
from factorix.application.data_api.history_contracts import SeriesInput
from factorix.application.integration_metrics import _p95
from factorix.modules.common import fetch_all
from factorix.modules.history_repository import get_history_provider
from factorix.platform.errors import AppError

from .calculations import Reading, coverage, ratio, result_unit, summarize
from .contracts import PREVIEW_ROWS, Sources

PAGE = 1000
MAX_READINGS = 150000
MAX_ROWS = 12000


async def read(session, tenant, row, b, period, limit):
    provider = get_history_provider()
    dataset = row["modes"][b.mode]
    gap = b.max_gap_ms or (row["expected_interval_ms"] or 0) * 2
    cursor = period.start - timedelta(milliseconds=gap)
    stop = period.end
    if row["valid_from"]:
        cursor = max(cursor, row["valid_from"])
    series = SeriesInput(point_id=str(b.source_id), mode=b.mode)
    samples = []
    while cursor < stop:
        until = min(cursor + timedelta(days=30), stop)
        page = await _points(provider, session, tenant, row, series, dataset, cursor, until, PAGE)
        if not page:
            cursor = until
            continue
        if any(p.timestamp < cursor or p.timestamp >= until for p in page):
            raise AppError(409, "HISTORY_CHANGED", "History boundaries changed during evaluation.")
        for p in page[:PAGE]:
            if samples and samples[-1].at >= p.timestamp:
                raise AppError(409, "HISTORY_CHANGED", "History timestamps are ambiguous.")
            samples.append(
                Reading(p.timestamp, p.value, p.quality.value if hasattr(p.quality, "value") else p.quality, p.id)
            )
        if len(samples) > limit:
            raise AppError(413, "REPORT_LIMIT", "Narrow the time range or choose a lower-frequency recorded source.")
        if len(page) > PAGE:
            if page[PAGE].timestamp <= samples[-1].at:
                raise AppError(409, "HISTORY_CHANGED", "A history page has an ambiguous boundary.")
            cursor = page[PAGE].timestamp
        else:
            cursor = until
    return samples


def row_for(source, at, metric, value, unit=None, quality="GOOD"):
    return dict(
        source_id=str(source["id"]),
        origin_id=str(source["origin_id"]),
        label=source["label"],
        time=at.isoformat(),
        metric=metric,
        value=value,
        unit=unit,
        quality=quality,
    )


async def alarms(session, ctx, block, period, source):
    params = {
        "tenant": ctx.tenant,
        "start": period.start,
        "end": period.end,
        "severities": getattr(block, "severity", []) or None,
        "visible": source["journal_visibility"],
        "origins": source["journal_origins"],
    }
    entries = await fetch_all(
        session,
        """SELECT a.origin_id,a.origin_incident_id,a.rule_name,a.severity,
            a.source_label,a.activated_at,a.acked_at,a.cleared_at
        """
        + alarm_views._SCOPE
        + """
        AND (CAST(:origins AS uuid[]) IS NULL OR a.origin_id=ANY(CAST(:origins AS uuid[])))
        AND a.activated_at<:end AND (a.cleared_at IS NULL OR a.cleared_at>:start)
        AND (CAST(:severities AS text[]) IS NULL OR a.severity=ANY(CAST(:severities AS text[])))
        ORDER BY a.activated_at,a.origin_id,a.origin_incident_id LIMIT 5001""",
        params,
    )
    if len(entries) > 5000:
        raise AppError(413, "REPORT_LIMIT", "Reduce the alarm window.")
    results = []
    counts = dict(opening=0, activated=0, critical=0, remaining=0, unacknowledged=0)
    for entry in entries:
        active = entry["activated_at"]
        acknowledged = entry["acked_at"] if entry["acked_at"] and entry["acked_at"] < period.end else None
        closed = entry["cleared_at"] if entry["cleared_at"] and entry["cleared_at"] < period.end else None
        counts["opening"] += active < period.start
        counts["activated"] += active >= period.start
        counts["critical"] += active >= period.start and entry["severity"] == "CRITICAL"
        counts["remaining"] += closed is None
        counts["unacknowledged"] += acknowledged is None
        if block.kind == "alarm_table":
            results.append(
                dict(
                    source_id=str(entry["origin_incident_id"]),
                    origin_id=str(entry["origin_id"]),
                    label=entry["rule_name"],
                    time=active.isoformat(),
                    metric="active_duration",
                    value=((closed or period.end) - max(period.start, active)).total_seconds(),
                    unit="s",
                    quality="GOOD",
                    severity=entry["severity"],
                    source=entry["source_label"],
                    ack_seconds=(acknowledged - active).total_seconds() if acknowledged else None,
                    cleared_at=closed.isoformat() if closed else None,
                )
            )
    if block.kind != "alarm_table" or not results:
        results.extend(row_for(source, period.start, k, v) for k, v in counts.items())
    return results


async def metrics(session, ctx, source, period):
    rows = await fetch_all(
        session,
        """SELECT bucket,channel,category,succeeded,failed,bytes_sent,retries,histogram
      FROM integration_metrics WHERE tenant_id=:tenant AND installation_id=:installation
       AND bucket>=:start AND bucket+interval '1 minute'<=:end ORDER BY bucket LIMIT 50001""",
        dict(tenant=ctx.tenant, installation=ctx.installation, start=period.start, end=period.end),
    )
    if len(rows) > 50000:
        raise AppError(413, "REPORT_LIMIT", "Narrow the integration metrics period.")
    by_channel = {}
    for r in rows:
        counters, hist = by_channel.setdefault((r["channel"], r["category"]), ({}, [0] * 10))
        for key in ("succeeded", "failed", "bytes_sent", "retries"):
            counters[key] = counters.get(key, 0) + r[key]
        for i, count in enumerate(r["histogram"]):
            hist[i] += count
    result = []
    for (channel, category), (counters, hist) in by_channel.items():
        for key, value in {**counters, "p95_upper_ms": _p95(hist)}.items():
            if value is not None:
                result.append(
                    row_for(
                        source,
                        period.start,
                        f"{channel}.{category}.{key}",
                        value,
                        "ms" if key == "p95_upper_ms" else None,
                    )
                )
    return result


def summarize_coverage(stats):
    expected = [s["expected_samples"] for s in stats]
    return dict(
        required_sources=sum(s["required_sources"] for s in stats),
        valid_sources=sum(s["valid_sources"] for s in stats),
        valid_samples=sum(s["valid_samples"] for s in stats),
        expected_samples=sum(expected) if expected and None not in expected else None,
        time_fraction=min((s["time_fraction"] for s in stats if s["time_fraction"] is not None), default=None),
        longest_gap_ms=max((s["longest_gap_ms"] for s in stats if s["longest_gap_ms"] is not None), default=None),
    )


def issue(block, source, code):
    messages = {
        "NO_VALID_RESULT": "No verified historical result. Check retention, type and recording mode.",
        "PARTIAL_COVERAGE": "Part of the requested period lacks valid evidence.",
        "UNEXPLAINED_RESET": "Counter decreased without reset evidence.",
        "NO_VALIDITY_INTERVAL": "Set a maximum gap before computing time coverage.",
        "INVALID_RATIO": "Choose two compatible interval totals with a nonzero denominator.",
        "NO_METRICS": "No complete measured minutes in this window.",
        "UNSUPPORTED_UNIT": "Choose a supported rate or power unit.",
        "SAMPLE": "Preview is limited to the first rows.",
    }
    return dict(
        block_id=str(block.id),
        source_id=str(source) if source else None,
        code=code,
        message=messages.get(code, "Check source evidence and the configured method."),
    )


async def evaluate_block(session, ctx, block, period, catalog, *, sample, remaining):
    rows = []
    issues = []
    stats = []
    evidence = []
    used = 0
    for b in block.bindings if isinstance(block, Sources) else ():
        source = catalog[b.source_id]
        span = None
        missing = None
        expected = None
        count = 0
        flags = set()
        if b.kind == "alarm_journal":
            data = await alarms(session, ctx, block, period, source)
        elif b.kind == "operational_metric":
            data = await metrics(session, ctx, source, period)
            if not data:
                flags.add("NO_METRICS")
        else:
            readings = await read(session, ctx.tenant, source, b, period, remaining - used)
            used += len(readings)
            cadence = source["expected_interval_ms"]
            values, segments, count, flags = summarize(readings, period, b, cadence)
            evidence.append((b, segments))
            if cadence:
                expected = ceil((period.end - period.start).total_seconds() * 1000 / cadence)
            if cadence or b.max_gap_ms:
                span, missing = coverage(segments, period)
                if missing:
                    flags.add("PARTIAL_COVERAGE")
            if block.kind in {"trend", "table"}:
                data = [
                    row_for(source, s.at, "observation", s.value, b.unit, s.quality)
                    for s in readings
                    if period.start <= s.at < period.end
                ]
                if len(data) > MAX_ROWS and not sample:
                    raise AppError(413, "REPORT_LIMIT", "Choose a shorter window for detailed rows.")
            else:
                data = [
                    row_for(
                        source,
                        period.start,
                        key,
                        value,
                        "s" if key.endswith("_s") else None if key in {"trips", "starts"} else result_unit(b),
                        "PARTIAL" if flags else "GOOD",
                    )
                    for key, value in values.items()
                ]
        rows.extend(data)
        stats.append(
            dict(
                required_sources=1,
                valid_sources=int(bool(data)),
                expected_samples=expected,
                valid_samples=count,
                time_fraction=span,
                longest_gap_ms=missing,
            )
        )
        issues.extend(issue(block, b.source_id, code) for code in sorted(flags))
    combined = summarize_coverage(stats)
    if getattr(block, "calculation", None) == "ratio":
        rows = []
        if len(evidence) == 2 and all(
            b.method in {"integral", "counter_delta"} and result_unit(b) for b, _ in evidence
        ):
            (x, a), (y, b) = evidence
            value, intervals = ratio(a, b, x.method, y.method)
            fraction, gap = coverage(intervals, period)
            combined.update(time_fraction=fraction, longest_gap_ms=gap)
            if gap:
                issues.append(issue(block, None, "PARTIAL_COVERAGE"))
            if value is not None:
                rows = [
                    row_for(
                        catalog[x.source_id],
                        period.start,
                        "ratio",
                        value,
                        f"{result_unit(x)}/{result_unit(y)}",
                        "PARTIAL" if issues else "GOOD",
                    )
                ]
        if not rows:
            issues.append(issue(block, None, "INVALID_RATIO"))
    if block.kind in {"trend", "table"}:
        rows.sort(key=lambda r: datetime.fromisoformat(r["time"]), reverse=getattr(block, "sort", None) == "time_desc")
    if sample and len(rows) > PREVIEW_ROWS:
        rows = rows[:PREVIEW_ROWS]
        issues.append(issue(block, None, "SAMPLE"))
    return dict(block_id=str(block.id), rows=rows, coverage=combined, issues=issues), used
