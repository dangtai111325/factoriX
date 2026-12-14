// Operation tracking.
//
// The console reports an operation as `running` until the installer's dispatcher returns, and the
// only other statuses it can report are the ones the dispatcher itself produced. There is no
// progress model here: the browser polls real state, and `elapsed` is the only thing it measures
// locally because that is the only thing it can know without asking.

import * as api from './api.js';

const FIRST_POLL_MS = 120;
const MAX_POLL_MS = 700;
const GROWTH = 1.3;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Start an action and follow it to a terminal state.
 *
 * Resolves with the dispatcher's own result object. Rejects with an Error carrying
 * `status` of `failed` or `cancelled` and the last snapshot for context.
 */
export async function run(name, body = {}, { onState, signal } = {}) {
  const created = await api.action(name, body);
  return follow(created.operation_id, { onState, signal });
}

export async function follow(operationId, { onState, signal } = {}) {
  let wait = FIRST_POLL_MS;
  for (;;) {
    const snapshot = await api.operation(operationId);
    if (onState) onState(snapshot);

    if (snapshot.status !== 'running') {
      if (snapshot.status === 'failed') {
        const failure = new Error(
          (snapshot.error && snapshot.error.message) ||
            'The action failed and the installer reported no further detail.',
        );
        failure.status = 'failed';
        failure.snapshot = snapshot;
        throw failure;
      }
      if (snapshot.status === 'cancelled') {
        const stopped = new Error('Stopped at a safe boundary.');
        stopped.status = 'cancelled';
        stopped.snapshot = snapshot;
        throw stopped;
      }
      return snapshot.result || { status: 'ok' };
    }

    if (signal && signal.aborted) return null;
    await sleep(wait);
    wait = Math.min(MAX_POLL_MS, Math.round(wait * GROWTH));
  }
}

/**
 * Ask the console to stop an operation. The answer is the installer's, forwarded unchanged: it may
 * accept, refuse, or not answer within the budget, and the caller must show which of those happened.
 */
export async function cancel(operationId, body = {}) {
  return api.cancel(operationId, body);
}

/** Local stopwatch over an operation the browser is waiting on. Never presented as progress. */
export function clock(onTick) {
  const started = Date.now();
  const tick = () => onTick(Date.now() - started);
  tick();
  const timer = setInterval(tick, 1000);
  return () => clearInterval(timer);
}

export function formatElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}
