"""Bounded historical reads shared by Preview and Generate. No Latest fallback."""

from __future__ import annotations

from datetime import datetime, timedelta
from math import ceil

from factorix.application.alarms import views as alarm_views
from factorix.application.data_api.history import _points
from factorix.application.data_api.history_contracts import SeriesInput
from factorix.application.integration_metrics import BOUNDS_MS, delivery_activity, percentile_upper
from factorix.modules.common import fetch_all
from factorix.modules.history_repository import get_history_provider
from factorix.platform.errors import AppError

from .calculations import Reading, Segment, combined_ratio, coverage, coverage_evidence, intersection, ratio, result_unit, summarize, sample_extrema
from .contracts import PREVIEW_ROWS, Sources

PAGE = 1000
MAX_READINGS = 150000
MAX_ROWS = 12000


async def read(session, tenant, row, b, period, limit):
    provider = get_history_provider()
    dataset = row["modes"][b.mode]
    gap = b.max_gap_ms or (row["expected_interval_ms"] or 0) * 2
    cursor = period.start - timedelta(milliseconds=gap)
    # Linear interpolation and counter deltas need the first following sample
    # at the right boundary. Never read beyond the configured evidence horizon.
    lookahead = b.method == "counter_delta" or b.interpolation == "linear"
    stop = period.end + timedelta(milliseconds=gap) if lookahead else period.end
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
            if p.timestamp >= period.end:
                if len(samples) > limit:
                    raise AppError(
                    413, "REPORT_LIMIT", "Narrow the time range or choose a lower-frequency recorded source."
                )
                return samples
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
        """WITH allowed AS (SELECT a.* """
        + alarm_views._SCOPE
        + """
        AND (CAST(:origins AS uuid[]) IS NULL OR a.origin_id=ANY(CAST(:origins AS uuid[])))
        AND a.activated_at<:end AND (a.cleared_at IS NULL OR a.cleared_at>:start)
        AND (CAST(:severities AS text[]) IS NULL OR a.severity=ANY(CAST(:severities AS text[]))))
        SELECT a.origin_id,a.origin_incident_id,a.rule_name,a.severity,a.source_label,
               a.activated_at,a.acked_at,a.cleared_at,j.activation,j.ack,j.closure,j.activations,j.events
        FROM allowed a LEFT JOIN LATERAL (
          SELECT min(t.occurred_at) FILTER (WHERE t.transition='ACTIVATE') AS activation,
                 min(t.occurred_at) FILTER (WHERE t.transition='ACK') AS ack,
                 min(t.occurred_at) FILTER (WHERE t.transition IN ('CLEAR','ADMIN_CLOSE')) AS closure,
                 count(*) FILTER (WHERE t.transition='ACTIVATE') AS activations,
                 jsonb_agg(jsonb_build_object('transition',t.transition,'at',t.occurred_at)
                           ORDER BY t.sequence) FILTER (WHERE t.occurred_at>=:start) AS events
            FROM alarm_transitions t WHERE t.tenant_id=:tenant AND t.incident_id=a.id
             AND t.origin_id=a.origin_id AND t.origin_epoch=a.origin_epoch AND t.occurred_at<:end
        ) j ON true
        ORDER BY a.activated_at,a.origin_id,a.origin_incident_id LIMIT 5001
        """,
        params,
    )
    if len(entries) > 5000:
        raise AppError(413, "REPORT_LIMIT", "Reduce the alarm window.")
    results = []
    flags = set()
    verified = 0
    counts = dict(opening=0, activated=0, critical=0, remaining=0, unacknowledged=0)
    for entry in entries:
        active, acknowledged, closed = entry["activation"], entry["ack"], entry["closure"]
        # The projection alone cannot prove a journal transition. Never count
        # ACK/CLEAR as an activation or invent a missing opening event.
        if (entry["activations"] != 1 or active != entry["activated_at"]
                or (entry["acked_at"] and entry["acked_at"] < period.end and acknowledged != entry["acked_at"])
                or (entry["cleared_at"] and entry["cleared_at"] < period.end and closed != entry["cleared_at"])):
            flags.add("JOURNAL_INCOMPLETE")
            continue
        verified += 1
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
                    activated_at=active.isoformat(), acked_at=acknowledged.isoformat() if acknowledged else None,
                    transitions=entry["events"] or [],
                )
            )
    if not verified:
        flags.add("NO_JOURNAL_COVERAGE")
        return [], flags
    if block.kind != "alarm_table" or not results:
        results.extend(row_for(source, period.start, k, v) for k, v in counts.items())
    return results, flags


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
    minutes = set()
    for r in rows:
        minutes.add(r["bucket"])
        counters, hist = by_channel.setdefault((r["channel"], r["category"]), ({}, [0] * (len(BOUNDS_MS) + 1)))
        for key in ("succeeded", "failed", "bytes_sent", "retries"):
            counters[key] = counters.get(key, 0) + r[key]
        for i, count in enumerate(r["histogram"]):
            hist[i] += count
    result = []
    for (channel, category), (counters, hist) in by_channel.items():
        p99 = percentile_upper(hist, 99)
        p95 = percentile_upper(hist, 95)
        counters["observations"] = counters.get("succeeded", 0) + counters.get("failed", 0)
        counters["latency_above_max"] = hist[-1]
        for key, value in {**counters, "p95_upper_ms": p95, "p99_upper_ms": p99}.items():
            if value is not None:
                result.append(
                    row_for(
                        source,
                        period.start,
                        f"{channel}.{category}.{key}",
                        value,
                        "ms" if key in {"p95_upper_ms", "p99_upper_ms"} else None,
                    )
                )
    activity = await delivery_activity(session, ctx.tenant, ctx.installation, period.start, period.end)
    for group in activity:
        hist = group["histogram"]
        values = {k: group[k] for k in ("unique_events", "deliveries", "attempts", "retries",
                                        "succeeded", "best_effort", "failed", "cancelled", "in_flight", "timed_attempts")}
        values.update(p95_upper_ms=group["p95_upper_ms"], p99_upper_ms=percentile_upper(hist, 99),
                      latency_above_max=hist[-1])
        for key, value in values.items():
            if value is not None:
                result.append(row_for(source, period.start, f'{group["channel"]}.delivery.{key}',
                                      value, "ms" if key.endswith("_ms") else None))
    spans = [Segment(start, start + timedelta(minutes=1), 1, 1) for start in sorted(minutes)]
    return result, spans


def summarize_coverage(stats):
    stats = [s for s in stats if s["required_sources"]]
    expected = [s["expected_samples"] for s in stats]
    return dict(
        required_sources=sum(s["required_sources"] for s in stats),
        valid_sources=sum(s["valid_sources"] for s in stats),
        valid_samples=sum(s["valid_samples"] for s in stats),
        expected_samples=sum(expected) if expected and None not in expected else None,
        # Fractions alone cannot establish simultaneous coverage. Callers with
        # intervals calculate their intersection rather than taking a minimum.
        time_fraction=stats[0]["time_fraction"] if len(stats) == 1 else None,
        longest_gap_ms=stats[0]["longest_gap_ms"] if len(stats) == 1 else None,
    )


def common_spans(groups):
    """Intersect source evidence without allocating counter deltas across boundaries."""
    if not groups or any(group is None for group in groups):
        return None
    normalized = [[Segment(s.start, s.end, 1, 1) for s in group] for group in groups]
    common = normalized[0]
    for group in normalized[1:]:
        common = [left for left, _ in intersection(common, group)]
    return common


def issue(block, source, code):
    messages = {
        "NO_VALID_RESULT": "No verified historical result. Check retention, type and recording mode.",
        "PARTIAL_COVERAGE": "Part of the requested period lacks valid evidence.",
        "UNEXPLAINED_RESET": "Counter decreased without reset evidence.",
        "NO_VALIDITY_INTERVAL": "Set a maximum gap before computing time coverage.",
        "INVALID_RATIO": "Choose compatible numerator and denominator pairs with shared evidence and a nonzero denominator.",
        "NO_METRICS": "No complete measured minutes in this window.",
        "NO_JOURNAL_COVERAGE": "No verified journal incidents establish coverage for this window.",
        "UNSUPPORTED_UNIT": "Choose a supported rate or power unit.",
        "INTERPOLATION_REQUIRED": "Choose step or linear interpolation for a time-weighted mean or integral.",
        "BATCH_PROVENANCE_UNAVAILABLE": "This history does not provide verified batch IDs.",
        "JOURNAL_INCOMPLETE": "An incident lacks a matching journal transition and was excluded.",
        "SCHEMA_REVISION_BOUNDARY": "The current model revision begins inside the requested window; earlier values are not comparable.",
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
    provenance = []
    coverage_groups = []
    used = 0
    for b in block.bindings if isinstance(block, Sources) else ():
        source = catalog[b.source_id]
        span = None
        missing = None
        gap_window = None
        expected = None
        count = 0
        flags = set()
        source_spans = None
        extrema = dict(min=None, max=None)
        if b.kind == "alarm_journal":
            data, flags = await alarms(session, ctx, block, period, source)
        elif b.kind == "operational_metric":
            data, source_spans = await metrics(session, ctx, source, period)
            if not data:
                flags.add("NO_METRICS")
            else:
                count = len(source_spans)
                expected = ceil((period.end - period.start).total_seconds() / 60)
                span, missing, gap_window = coverage_evidence(source_spans, period)
                if missing:
                    flags.add("PARTIAL_COVERAGE")
        else:
            readings = await read(session, ctx.tenant, source, b, period, remaining - used)
            used += len(readings)
            cadence = source["expected_interval_ms"]
            values, segments, count, flags = summarize(readings, period, b, cadence)
            if source["valid_from"] and period.start < source["valid_from"]:
                flags.add("SCHEMA_REVISION_BOUNDARY")
            extrema = sample_extrema(readings, period, b)
            if b.method == "batch_sum" and "MISSING_BATCH_ID" in flags:
                flags.add("BATCH_PROVENANCE_UNAVAILABLE")
            evidence.append((b, segments))
            if cadence:
                expected = ceil((period.end - period.start).total_seconds() * 1000 / cadence)
            if (cadence or b.max_gap_ms) and "INTERPOLATION_REQUIRED" not in flags:
                source_spans = segments
                span, missing, gap_window = coverage_evidence(segments, period)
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
        source_stats = dict(
            required_sources=1, valid_sources=int(bool(data) and (
                b.kind in {"alarm_journal", "operational_metric"} or count > 0 or bool(span)
            )), expected_samples=expected, valid_samples=count, time_fraction=span, longest_gap_ms=missing,
        )
        cadence = source["expected_interval_ms"]
        provenance.append(
            dict(
                source_id=str(b.source_id),
                origin_id=str(b.origin_id),
                label=source["label"],
                kind=b.kind,
                schema_revision=b.schema_revision,
                epoch=source["epoch"],
                mode=b.mode,
                method=b.method,
                unit=b.unit,
                result_unit=result_unit(b),
                quality_policy=b.quality_policy,
                interpolation=b.interpolation,
                max_gap_ms=b.max_gap_ms or (cadence * 2 if cadence else None),
                reset_policy=b.reset_policy,
                rollover_value=b.rollover_value,
                extrema=extrema,
                coverage=source_stats,
                issues=sorted(flags),
            )
        )
        for item in data:
            item.update(method=b.method, schema_revision=b.schema_revision, epoch=source["epoch"],
                        history_mode=b.mode, quality_policy=b.quality_policy, interpolation=b.interpolation)
            if flags and item.get("quality") == "GOOD" and block.kind not in {"trend", "table"}:
                item["quality"] = "PARTIAL"
        rows.extend(data)
        stats.append(source_stats)
        coverage_groups.append(source_spans)
        for code in sorted(flags):
            detail = issue(block, b.source_id, code)
            if code == "PARTIAL_COVERAGE" and gap_window:
                start, end = gap_window
                detail.update(
                    source_label=source["label"], gap_from=start.isoformat(), gap_to=end.isoformat(),
                )
                detail["message"] = "Coverage is incomplete for this source."
            issues.append(detail)
    combined = summarize_coverage(stats)
    common = common_spans(coverage_groups)
    if common is not None:
        combined["time_fraction"], combined["longest_gap_ms"] = coverage(common, period)
    if getattr(block, "calculation", None) == "ratio":
        rows = []
        if len(evidence) == len(block.bindings) and all(
            b.method in {"integral", "counter_delta"} and result_unit(b) for b, _ in evidence
        ):
            (x, a), (y, b) = evidence[:2]
            if len(evidence) == 2:
                value, intervals = ratio(a, b, x.method, y.method)
            else:
                value, intervals = combined_ratio(evidence, common)
            # Unknown validity policy stays unknown; counter deltas may also
            # require stricter boundaries than the raw source overlap.
            if common is not None:
                common = common_spans([intervals])
                fraction, gap = coverage(common, period)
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
                rows[0]["ratio_inputs"] = [
                    {key: item[key] for key in ("source_id", "origin_id", "mode", "method", "unit", "result_unit",
                      "schema_revision", "epoch", "quality_policy", "interpolation", "max_gap_ms")}
                    for item in provenance
                ]
                if len(evidence) > 2:
                    rows[0]["label"] = "Combined ratio"
        if not rows:
            issues.append(issue(block, None, "INVALID_RATIO"))
    if block.kind in {"trend", "table"}:
        rows.sort(key=lambda r: datetime.fromisoformat(r["time"]), reverse=getattr(block, "sort", None) == "time_desc")
    if sample and len(rows) > PREVIEW_ROWS:
        rows = rows[:PREVIEW_ROWS]
        issues.append(issue(block, None, "SAMPLE"))
    return dict(block_id=str(block.id), rows=rows, coverage=combined, issues=issues,
                sources=provenance, _coverage_spans=common), used
