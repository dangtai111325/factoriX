"""Sequential latest-state reference for the in-memory ingestion worker fixtures."""

from __future__ import annotations

from typing import Any
from uuid import UUID


class LatestReference:
    def __init__(self) -> None:
        self.states: dict[UUID, dict[str, Any]] = {}

    def apply(
        self, latest: list[dict[str, Any]], prior: dict[UUID, list[dict[str, Any]]],
    ) -> dict[UUID, dict[str, Any]]:
        accepted = {}
        for row in latest:
            sid = row["signal_id"]
            for sample in [*prior.get(sid, []), row]:
                previous = self.states.get(sid)
                if previous is not None and sample["_sort_key"] <= previous["_sort_key"]:
                    continue
                if previous is None or previous["data_epoch"] != sample["data_epoch"]:
                    previous = {}
                fields = ("value", "quality", "reason_code")
                changed = not previous or any(sample[key] != previous[key] for key in fields)
                good = sample["quality"] == "GOOD" and sample["value"] is not None
                accepted[sid] = self.states[sid] = {
                    **sample,
                    "last_value_changed_at": sample["event_time"] if changed else previous["last_value_changed_at"],
                    "last_good_event_time": sample["event_time"] if good else previous.get("last_good_event_time"),
                    "last_good_source_time": sample["source_time"] if good else previous.get("last_good_source_time"),
                    "retained_good": {"v": sample["value"]} if good else previous.get("retained_good"),
                }
        return accepted
