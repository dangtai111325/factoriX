import test from 'node:test';
import assert from 'node:assert/strict';
import { activeRows, checkpointSummary, oldestAge, peerName, syncStateLabel } from '../src/pages/16_Edge/progressSummary';
import type { SyncProgressResponse, SyncStatusResponse } from '../src/features/edge';

const row = (state: string, cnt = 1) => ({ state, cnt, stream_kind: 'signal_operational', oldest_at: '2026-12-26T05:00:00Z' });

test('Center backlog excludes applied totals, policy exclusions and quarantine', () => {
  const active = activeRows({ role: 'CENTER', stream_counts: [
    row('APPLIED', 800694), row('POLICY_EXCLUDED', 12), row('QUARANTINED'), row('RECEIVED', 4),
    row('APPLYING'), row('WAITING_METADATA'),
  ], checkpoints: [] });
  assert.equal(active.reduce((sum, item) => sum + item.cnt, 0), 6);
  assert.equal(oldestAge(active, '2026-12-26T05:01:01Z'), '1m 1s');
  assert.equal(oldestAge(active, '2026-12-26T04:59:59Z'), 'Clock skew');
  assert.equal(oldestAge([], '2026-12-26T05:01:01Z'), '—');
});

test('Edge active matches dispatch states, independent of other retained records', () => {
  const active = activeRows({ role: 'EDGE', stream_counts: ['READY', 'IN_FLIGHT', 'RECEIPTED', 'ACKED', 'PREPARED',
    'GAP', 'FENCED', 'REPAIR'].map(state => row(state)), checkpoints: [] });
  assert.deepEqual(active.map(r => r.state), ['READY', 'IN_FLIGHT', 'RECEIPTED']);
});

test('Coverage resumes after a break and is never subtracted to produce backlog', () => {
  const checkpoint: SyncProgressResponse['checkpoints'][number] = {
    peer_installation_id: 'peer', stream_kind: 'latest_signal', stream_generation: 'gen', contiguous_received: 0,
    contiguous_applied: 0, next_send_seq: 1, updated_at: '', live_transport: 'WSS_V1',
    received_after_break: 801404, applied_after_break: 800694, first_applied_after_break: 274,
  };
  assert.deepEqual(checkpointSummary(checkpoint), {
    received: 801404, applied: 800694, breakStart: 1, resumes: 274, historicalLive: true,
  });
  assert.deepEqual(checkpointSummary({ ...checkpoint, stream_kind: 'signal_operational', contiguous_received: 442846,
    contiguous_applied: 399502, received_after_break: 0, applied_after_break: 43332, first_applied_after_break: 399505,
  }), { received: 442846, applied: 442834, breakStart: 399503, resumes: 399505, historicalLive: false });
  assert.equal(checkpointSummary({ ...checkpoint, applied_after_break: undefined }).applied, null);
});

test('A transmitting peer need not be empty, even if its heartbeat says UP_TO_DATE', () => {
  const base = { sync_state: 'UP_TO_DATE', link_status: 'ONLINE' } as const;
  assert.equal(syncStateLabel({ ...base, sync_progress: 'TRANSMITTING' }), 'Transmitting');
  const active = { ...base, sync_state: 'CATCHING_UP', sync_progress: 'TRANSMITTING' } as const;
  assert.equal(syncStateLabel(active), 'Transmitting');
  assert.equal(syncStateLabel({ ...active, link_status: 'OFFLINE' }), 'CATCHING_UP');
  assert.equal(syncStateLabel({ ...active, sync_state: 'PAUSED' }), 'PAUSED');
  assert.equal(syncStateLabel({ ...active, sync_progress: 'EMPTY' }), 'CATCHING_UP');
  assert.equal(syncStateLabel({ ...base, sync_progress: 'EMPTY' }), 'No pending sends');
  assert.equal(syncStateLabel({ ...base, link_status: 'OFFLINE', sync_progress: 'EMPTY' }), 'Unknown');
  assert.equal(syncStateLabel({ ...base, sync_state: 'PAUSED' }), 'PAUSED');
  const status = { role: 'EDGE', center: { installation_id: 'c', label: 'Office' } } as SyncStatusResponse;
  assert.equal(peerName(status, 'c'), 'Office');
  assert.equal(peerName(status, 'old'), 'old');
});
