import assert from 'node:assert/strict';
import test from 'node:test';
import { createSecretSession, type RevealedSecret } from '../src/features/integrations/secretSession';

test('a completed request can reveal a credential after its page went offline', async () => {
  const shown: (RevealedSecret | null)[] = [];
  const session = createSecretSession(value => shown.push(value));
  const pending = session.capture();
  const key: RevealedSecret = { kind: 'key', value: 'synthetic-key' };
  await Promise.resolve().then(() => pending(key));
  session.capture()({ kind: 'webhook', value: 'unexpected-replacement' });
  assert.deepEqual(shown, [key]);
  session.clear();
  assert.deepEqual(shown, [key, null]);
});

test('closing or pagehide discards late responses but permits a new request', () => {
  const shown: (RevealedSecret | null)[] = [];
  const session = createSecretSession(value => shown.push(value));
  const pending = session.capture();
  session.clear();
  pending({ kind: 'key', value: 'late-key' });
  const fresh: RevealedSecret = { kind: 'webhook', value: 'fresh-secret' };
  session.capture()(fresh);
  session.clear();
  pending({ kind: 'webhook', value: 'late-webhook' });
  assert.deepEqual(shown, [null, fresh, null]);
});

test('a previous admin cannot reveal a pending result in a new session', () => {
  const shown: (RevealedSecret | null)[] = [];
  const previous = createSecretSession(value => shown.push(value));
  const pending = previous.capture();
  previous.invalidate();
  const current = createSecretSession(value => shown.push(value));
  pending({ kind: 'key', value: 'previous-user' });
  current.capture()({ kind: 'webhook', value: '' });
  assert.deepEqual(shown, []);
});
