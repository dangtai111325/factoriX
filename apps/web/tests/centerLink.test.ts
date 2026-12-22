import test from 'node:test';
import assert from 'node:assert/strict';
import { centerLink } from '../src/pages/16_Edge/centerLink';

test('a pairing is not proof of a live Center link', () => {
  assert.equal(centerLink({ paired: false }).variant, 'neutral');
  assert.equal(centerLink({ paired: true }).variant, 'error');
  assert.equal(centerLink({ paired: true, link_status: 'PAIRING' }).variant, 'warning');
  const offline = centerLink({ paired: true, link_status: 'OFFLINE' });
  assert.equal(offline.variant, 'error');
  assert.match(offline.message ?? '', /heartbeat overdue/);
});

test('a healthy heartbeat does not hide a pause or a security suspension', () => {
  const online = { paired: true, link_status: 'ONLINE' } as const;
  assert.equal(centerLink(online).message, null);
  assert.equal(centerLink({ ...online, center_paused: true }).variant, 'warning');
  assert.equal(centerLink({ ...online, local_paused: true }).variant, 'warning');
  assert.equal(centerLink({ ...online, security_suspended: true, paused: true }).variant, 'error');
});
