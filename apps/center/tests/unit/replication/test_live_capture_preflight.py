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
