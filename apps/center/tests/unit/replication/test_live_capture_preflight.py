from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from factorix.application.replication.capture import stage_capture_intents_in_pool


@pytest.mark.asyncio
@pytest.mark.parametrize('paired,state,expected', [
    (False, None, []), (True, None, []), (True, 'WSS_V1', ['signal_operational']),
    (True, 'LEGACY', ['latest_signal', 'signal_operational']),
])
async def test_capture_preflight_preserves_locked_authority(paired, state, expected):
    import json
    from datetime import datetime, timezone
    events = []

    class Connection:
        @asynccontextmanager
        async def transaction(self):
            events.append('transaction')
            yield self

        async def fetchval(self, sql, *args):
            events.append('preflight')
            return paired

        async def execute(self, sql, *args):
            if 'advisory_xact_lock' in sql:
                events.append('lock')

        async def fetchrow(self, sql, *args):
            assert events[-1] == 'lock'
            return None if state is None else {'live_transport': state}

        async def fetch(self, sql, *args):
            rows = json.loads(args[-1])
            assert [r['stream_kind'] for r in rows] == expected
            return rows

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield Connection()

    rows = [(dict(stream_kind=kind, source_kind='signal', source_id=uuid4(), source_epoch=1,
                  event_key=kind, event_time=datetime.now(timezone.utc)), {})
            for kind in ('latest_signal', 'signal_operational')]
    inserted = await stage_capture_intents_in_pool(Pool(), tenant_id=uuid4(), batch_id=uuid4(),
        owner_id='fixture', owner_lock_key=None, intents=rows)
    assert [kind for kind, _ in inserted] == expected
    assert events == (['preflight','transaction','lock'] if paired else ['preflight'])


@pytest.mark.asyncio
async def test_wss_latest_only_avoids_history_index_reads(monkeypatch):
    from factorix.application.replication import capture

    class Connection:
        async def execute(self, sql, *args):
            assert "advisory_xact_lock" in sql or "synchronous_commit" in sql

        async def fetchrow(self, sql, *args):
            if "installation_profile" in sql:
                return {"role": "EDGE", "installation_id": uuid4()}
            if "peer_trust" in sql:
                return {"id": uuid4(), "live_transport": "WSS_V1", "export_scope_json": {}}
            assert "sync_policies" in sql
            return {"default_mode": "LATEST", "rules_json": []}

        async def fetch(self, sql, *args):
            assert "FROM resources" in sql
            return []

    records = [
        dict(stream_kind=kind, source_kind="signal", source_id=uuid4(), event_key=kind)
        for kind in ("latest_signal", "signal_operational")
    ]
    monkeypatch.setattr(capture, "_build_ingestion_capture_records", lambda *a, **kw: records)
    result = await capture.capture_ingestion_batch_in_conn(
        Connection(), tenant_id=uuid4(), latest_rows=[], td_records=[]
    )
    assert result == {"skipped_policy": 1, "captured": 0, "quota_gaps": 0}


@pytest.mark.parametrize("intent", [True, False])
@pytest.mark.parametrize("mode,rules,expected", [
    ("LATEST", [], []),
    ("FULL_HISTORY", [], ["a", "b"]),
    ("LOCAL_ONLY", [{"mode": "FULL_HISTORY", "selector_kind": "signal", "selector_id": "a"}], ["a"]),
    ("LATEST", [{"mode": "FULL_HISTORY", "selector_kind": "field", "selector_id": "b"}], ["b"]),
    ("LATEST", [{"mode": "FULL_HISTORY", "selector_kind": "resource", "selector_id": "plant"}], ["a", "b"]),
    ("LATEST", None, ["a", "b"]),
])
def test_scope_history_journal_by_policy_without_excluding_possible_matches(intent, mode, rules, expected):
    from factorix.application.replication.capture import _history_candidates

    records = [dict(stream_kind="signal_operational", source_id=k) for k in ("a", "b")]
    if intent:
        records = [(r, {}) for r in records]
    selected = _history_candidates({"default_mode": mode, "rules_json": rules}, records, intent=intent)
    assert [(r[0] if intent else r)["source_id"] for r in selected] == expected
