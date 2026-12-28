"""Evidence intervals for historical KPIs. Never extrapolate through an unobserved gap."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import fsum, isfinite
from statistics import fmean

from .contracts import Binding, Period


@dataclass(frozen=True, slots=True)
class Reading:
    at: datetime
    value: object
    quality: str
    event_id: str
    reset: bool = False
    batch_id: str | None = None


@dataclass(frozen=True, slots=True)
class Segment:
    start: datetime
    end: datetime
    value: object
    last: object
    delta: float | None = None

    def seconds(self):
        return (self.end - self.start).total_seconds()

    def clip(self, start, end):
        left = max(start, self.start)
        right = min(end, self.end)
        if right <= left:
            return None
        if self.delta is not None and (left, right) != (self.start, self.end):
            # A counter jump cannot be split proportionally without evidence.
            return None

        def at(t):
            if self.value == self.last:
                return self.value
            return self.value + (self.last - self.value) * (t - self.start).total_seconds() / self.seconds()

        return Segment(left, right, at(left), at(right), self.delta)


def coverage_evidence(intervals, period):
    """Measure sorted intervals, keeping the earliest longest gap without storing all gaps."""
    cursor = period.start
    gap_start = gap_end = cursor
    valid = 0.0
    for segment in intervals:
        left, right = max(segment.start, cursor), min(segment.end, period.end)
        if right <= left:
            continue
        if left - cursor > gap_end - gap_start:
            gap_start, gap_end = cursor, left
        valid += (right - left).total_seconds()
        cursor = right
    if period.end - cursor > gap_end - gap_start:
        gap_start, gap_end = cursor, period.end
    duration = round((gap_end - gap_start).total_seconds() * 1000)
    fraction = min(1.0, valid / (period.end - period.start).total_seconds())
    return fraction, duration, (gap_start, gap_end) if gap_end > gap_start else None


def coverage(intervals, period):
    fraction, duration, _ = coverage_evidence(intervals, period)
    return fraction, duration


def intersection(a, b):
    """Keep only simultaneous evidence and recalculate the edges of linear intervals."""
    i = j = 0
    while i < len(a) and j < len(b):
        x, y = a[i], b[j]
        left = x.clip(y.start, y.end)
        right = y.clip(x.start, x.end)
        if left and right:
            yield left, right
        if x.end <= y.end:
            i += 1
        if y.end <= x.end:
            j += 1


def _number(v):
    return type(v) in (int, float) and isfinite(v)


def _valid(r: Reading, binding: Binding):
    return r.value is not None and (
        r.quality == "GOOD" or (r.quality == "UNCERTAIN" and binding.quality_policy == "include_uncertain")
    )


def _delta(a: Reading, b: Reading, binding: Binding):
    if b.value >= a.value:
        return b.value - a.value
    if binding.reset_policy == "declared_reset" and b.reset and b.value == 0:
        return 0
    if binding.reset_policy == "declared_rollover" and 0 <= b.value < a.value < binding.rollover_value:
        return binding.rollover_value - a.value + b.value
    return None


def intervals(readings: list[Reading], period: Period, binding: Binding, gap_ms: int):
    evidence = []
    flags = set()
    for i, r in enumerate(readings):
        if r.at >= period.end:
            break
        following = readings[i + 1] if i + 1 < len(readings) else None
        if not _valid(r, binding):
            continue
        horizon = r.at + timedelta(milliseconds=gap_ms)
        finish = min(following.at if following else period.end, horizon)
        if finish <= period.start:
            continue
        numerical = binding.method not in ("quality_summary", "state_duration")
        if numerical and not _number(r.value):
            continue
        last = r.value
        delta = None
        if binding.method == "counter_delta" or (numerical and binding.interpolation == "linear"):
            if (
                not following
                or following.at > horizon
                or not _valid(following, binding)
                or not _number(following.value)
            ):
                continue
            if binding.method == "counter_delta":
                delta = _delta(r, following, binding)
                if delta is None:
                    flags.add("UNEXPLAINED_RESET")
                    continue
            else:
                last = following.value
        segment = Segment(r.at, finish, r.value, last, delta).clip(period.start, period.end)
        if segment:
            evidence.append(segment)
    return evidence, flags


def total(segments, method):
    if not segments:
        return None
    if method == "counter_delta":
        if all(type(s.delta) is int for s in segments):
            return sum(s.delta for s in segments)
        return fsum(s.delta for s in segments)
    area = fsum((s.value + s.last) * 0.5 * s.seconds() for s in segments)
    if method == "time_mean":
        return area / fsum(s.seconds() for s in segments)
    if method == "integral":
        return area / 3600
    raise ValueError("The calculation requires an interval-based method")


def ratio(left, right, left_method, right_method):
    paired = list(intersection(left, right))
    x = [a for a, b in paired]
    y = [b for a, b in paired]
    if not x:
        return None, x
    denominator = total(y, right_method)
    return (total(x, left_method) / denominator if denominator else None), x


def combined_ratio(evidence, common):
    """Sum like units across pairs, restricted to the same verified interval for every input."""
    units = [result_unit(binding) for binding, _ in evidence]
    if not all(units) or len(set(units[::2])) != 1 or len(set(units[1::2])) != 1:
        return None, []
    if not common:
        return None, []
    windows = []
    for span in common:
        if windows and windows[-1].end == span.start:
            windows[-1] = Segment(windows[-1].start, span.end, 1, 1)
        else:
            windows.append(span)
    totals = []
    for binding, segments in evidence:
        clipped = [left for left, _ in intersection(segments, windows)]
        # A counter spanning a gap or incompatible boundary cannot be prorated.
        if fsum(s.seconds() for s in clipped) != fsum(s.seconds() for s in common):
            return None, []
        totals.append(total(clipped, binding.method))
    divisor = fsum(totals[1::2])
    return (fsum(totals[::2]) / divisor if divisor else None), common


def result_unit(binding):
    if binding.method != "integral":
        return binding.unit
    return {"kW": "kWh", "MW": "MWh", "W": "Wh", "t/h": "t", "m³/h": "m³", "m3/h": "m3", "kg/h": "kg"}.get(binding.unit)


def states(segments):
    durations = {"RUN": 0.0, "STOP": 0.0, "TRIP": 0.0}
    last = end = None
    starts = trips = 0
    downtime = longest = 0.0
    for s in segments:
        state = ("RUN" if s.value else "STOP") if isinstance(s.value, bool) else str(s.value).upper()
        if state not in durations:
            continue
        durations[state] += s.seconds()
        if end != s.start:
            last = None
            downtime = 0
        if last and state != last:
            starts += state == "RUN"
            trips += state == "TRIP"
        downtime = downtime + s.seconds() if state != "RUN" else 0
        longest = max(longest, downtime)
        last, end = state, s.end
    return {
        **{k.lower() + "_s": v for k, v in durations.items()},
        "starts": starts,
        "trips": trips,
        "longest_stop_s": longest,
    }


def sample_extrema(readings, period, binding):
    values = [r.value for r in readings if period.start <= r.at < period.end and _valid(r, binding) and _number(r.value)]
    return dict(min=min(values) if values else None, max=max(values) if values else None)


def quality_durations(readings, period, gap_ms, binding):
    """Classify only bounded evidence. Unobserved time remains unknown."""
    durations = {"good_s": 0.0, "stale_s": 0.0, "unknown_s": 0.0}
    valid = []
    observed = False
    for i, r in enumerate(readings):
        end = min(period.end, r.at + timedelta(milliseconds=gap_ms),
                  readings[i + 1].at if i + 1 < len(readings) else period.end)
        start = max(period.start, r.at)
        if end <= start:
            continue
        observed = True
        seconds = (end - start).total_seconds()
        if r.quality == "GOOD" and r.value is not None:
            durations["good_s"] += seconds
            valid.append(Segment(start, end, 1, 1))
        elif r.quality == "STALE":
            durations["stale_s"] += seconds
        elif r.quality == "UNCERTAIN" and binding.quality_policy == "include_uncertain" and r.value is not None:
            valid.append(Segment(start, end, 1, 1))
    if not observed:
        return {}, []
    duration = (period.end - period.start).total_seconds()
    durations["unknown_s"] = max(0.0, duration - durations["good_s"] - durations["stale_s"])
    return durations, valid


def summarize(readings: list[Reading], period: Period, binding: Binding, expected_ms: int | None):
    """Return raw (unrounded) values, evidence, valid count and explicit missing reasons."""
    gap = binding.max_gap_ms or (expected_ms * 2 if expected_ms else None)
    if any(a.at >= b.at for a, b in zip(readings, readings[1:])):
        raise ValueError("Readings must be strictly ordered by source time")
    samples = [r for r in readings if period.start <= r.at < period.end and _valid(r, binding)]
    spans, flags = intervals(readings, period, binding, gap) if gap else ([], {"NO_VALIDITY_INTERVAL"})
    method = binding.method
    numeric = [r.value for r in samples if _number(r.value)]
    values = {}
    if method in ("time_mean", "integral") and binding.interpolation == "none":
        spans = []
    if method in ("min", "max", "sample_mean"):
        if numeric:
            if method == "sample_mean" and all(type(value) is int for value in numeric):
                # Sum before division. An integral mean needs no conversion to float.
                numerator = sum(numeric)
                quotient, remainder = divmod(numerator, len(numeric))
                values[method] = numerator / len(numeric) if remainder else quotient
            else:
                values[method] = {"min": min, "max": max, "sample_mean": fmean}[method](numeric)
    elif method in ("time_mean", "integral", "counter_delta"):
        if method in ("time_mean", "integral") and binding.interpolation == "none":
            spans = []
            flags.add("INTERPOLATION_REQUIRED")
        elif method == "integral" and not result_unit(binding):
            spans = []
            flags.add("UNSUPPORTED_UNIT")
        elif spans:
            values[method] = total(spans, method)
    elif method == "quality_summary" and gap:
        values, spans = quality_durations(readings, period, gap, binding)
    elif method == "state_duration" and spans:
        spans = [s for s in spans if isinstance(s.value, bool) or str(s.value).upper() in {"RUN", "STOP", "TRIP"}]
        if spans:
            values = states(spans)
            values["unknown_s"] = (period.end - period.start).total_seconds() - fsum(s.seconds() for s in spans)
    elif method == "batch_sum":
        batches = {}
        for r in samples:
            if not r.batch_id or not _number(r.value):
                flags.add("MISSING_BATCH_ID")
            elif r.batch_id in batches and batches[r.batch_id] != r.value:
                flags.add("BATCH_CONFLICT")
            else:
                batches[r.batch_id] = r.value
        if batches and "BATCH_CONFLICT" not in flags:
            add = sum if all(type(value) is int for value in batches.values()) else fsum
            values[method] = add(batches.values())
    if not values:
        flags.add("NO_VALID_RESULT")
    count = len(numeric) if method in ("min", "max", "sample_mean", "time_mean", "integral", "counter_delta") else len(samples)
    return values, spans, count, flags
