from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from factorix.application.replication.live_apply import live_source_evidence, newer_live_sample
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import LiveSample

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
SAMPLE = LiveSample(source_kind="signal", source_id="sensor-one", source_epoch=4, sample_seq=5,
                    event_uid="event-a", source_time=NOW, received_time=NOW,
                    acquired_at=NOW - timedelta(milliseconds=20), value=12.5, quality="GOOD")


def test_canonical_live_order_and_retry_conflict():
    current = {"origin_epoch": 4, "edge_received_time": NOW, "source_evidence_json": live_source_evidence(SAMPLE)}
    assert newer_live_sample(SAMPLE, None)
    assert not newer_live_sample(SAMPLE, current)
    assert not newer_live_sample(replace(SAMPLE, received_time=NOW - timedelta(seconds=1), sample_seq=6), current)
    assert newer_live_sample(replace(SAMPLE, received_time=NOW + timedelta(seconds=1), sample_seq=1), current)
    assert newer_live_sample(replace(SAMPLE, source_epoch=5, received_time=NOW - timedelta(seconds=1)), current)
    assert newer_live_sample(replace(SAMPLE, event_uid="event-b"), current)
    with pytest.raises(AppError) as exc:
        newer_live_sample(replace(SAMPLE, value=14), current)
    assert exc.value.code == "LIVE_SAMPLE_CONFLICT"


def test_legacy_cutover_does_not_compare_durable_sequence_or_clock():
    current = {"origin_epoch": 4, "edge_received_time": NOW, "event_time": NOW + timedelta(days=1),
               "ordering_key": "4:legacy-sequence-has-no-live-meaning"}
    assert newer_live_sample(SAMPLE, current)
    assert not newer_live_sample(replace(SAMPLE, received_time=NOW - timedelta(seconds=1)), current)
    assert not newer_live_sample(replace(SAMPLE, source_epoch=3), current)
