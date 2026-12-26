"""Production dates are dates of shift start. All persisted boundaries are UTC and half-open."""

from __future__ import annotations

import calendar
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from factorix.platform.errors import AppError
from .contracts import Shift, Schedule

DAY = timedelta(days=1)


def _utc(day, value, zone, issues):
    wall = datetime.combine(day, time.fromisoformat(value))
    first = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    other = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    if first != other:
        if first.astimezone(zone).replace(tzinfo=None) != wall:
            issues.add("Skipped local time shifted forward by the DST gap.")
        else:
            issues.add("Ambiguous local time uses the first occurrence.")
    return first


def _minute(value):
    t = time.fromisoformat(value)
    return t.hour * 60 + t.minute


def validate_shifts(shift: Shift):
    occupied = set()
    names = set()
    for period in shift.periods:
        start, end = map(_minute, (period.start_local, period.end_local))
        slots = {minute % 1440 for minute in range(start, end + (1440 if end < start else 0))}
        if not slots or slots & occupied or period.name.casefold() in names:
            raise AppError(422, "INVALID_SHIFT", "Use unique shift names and non-overlapping, non-empty shifts.")
        occupied.update(slots)
        names.add(period.name.casefold())
    return {f"{1440 - len(occupied)} minutes outside shifts each day."} if len(occupied) < 1440 else set()


def _range(start, end, zone):
    if end <= start:
        raise AppError(422, "INVALID_LOCAL_TIME", "This local period collapses at a timezone transition.")
    return {"from": start.isoformat(), "to": end.isoformat(), "timezone": zone.key}


def shifts(shift: Shift, day: date):
    zone = ZoneInfo(shift.timezone)
    issues = validate_shifts(shift)
    windows = []
    for p in sorted(shift.periods, key=lambda p: p.start_local):
        start = _utc(day, p.start_local, zone, issues)
        end = _utc(day + DAY if p.end_local < p.start_local else day, p.end_local, zone, issues)
        if windows and start < datetime.fromisoformat(windows[-1]["range"]["to"]):
            raise AppError(422, "INVALID_LOCAL_TIME", "Shifts overlap at a timezone transition.")
        windows.append({"name": p.name, "production_date": day.isoformat(), "range": _range(start, end, zone)})
    return {"windows": windows, "issues": sorted(issues)}


def _month(day, delta, requested):
    year, month = divmod(day.year * 12 + day.month - 1 + delta, 12)
    return date(year, month + 1, min(requested, calendar.monthrange(year, month + 1)[1]))


def upcoming(schedule: Schedule, shift: Shift | None, after: datetime, *, previous=False):
    """Calendar arithmetic, not fixed 24 h offsets. Monthly dates clamp to the end of short months."""
    kind = schedule.frequency
    if kind == "manual":
        return {"next": [], "issues": []}
    if kind == "shift" and (not shift or shift.timezone != schedule.timezone):
        raise AppError(422, "SHIFT_TIMEZONE", "Select a shift in the schedule timezone.")
    zone = ZoneInfo(schedule.timezone)
    grace = timedelta(minutes=schedule.grace_minutes)
    base = (after - grace).astimezone(zone).date()
    issues = set()
    choices = []
    offsets = {"shift": range(-3, 5), "weekly": range(-7, 23)}
    for day_offset in offsets.get(kind, range(-1, 5)):
        day = base + day_offset * DAY
        if kind == "shift":
            preview = shifts(shift, day)
            issues.update(preview["issues"])
            for window in preview["windows"]:
                period = window["range"]
                choices.append((datetime.fromisoformat(period["to"]) + grace, period))
            continue
        if kind == "weekly":
            if day.isoweekday() not in schedule.weekdays:
                continue
            prior = day - 7 * DAY
        elif kind == "monthly":
            day = _month(base, day_offset, schedule.month_day)
            prior = _month(day, -1, schedule.month_day)
        else:
            prior = day - DAY
        close = _utc(day, "00:00", zone, issues)
        run_at = _utc(day, schedule.local_time, zone, issues) + grace
        choices.append((run_at, _range(_utc(prior, "00:00", zone, issues), close, zone)))
    choices.sort(key=lambda pair: pair[0])
    due = [(t, w) for t, w in choices if t <= after] if previous else [(t, w) for t, w in choices if t > after]
    return {
        "next": [{"scheduled_at": t.isoformat(), "range": w} for t, w in (due[-1:] if previous else due[:3])],
        "issues": sorted(issues),
    }
