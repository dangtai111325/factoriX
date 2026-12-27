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

function invalid(message = 'The console returned an invalid operation response. Check the instance before retrying.') {
  return Object.assign(new Error(message), { status: 'failed', code: 'invalid_operation' });
}

const object = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const text = (value) => typeof value === 'string' && value.trim().length > 0;

export async function begin(name, body) {
  const created = await api.action(name, body);
  if (!text(created.operation_id) || created.action !== name || created.status !== 'running') throw invalid();
  return created.operation_id;
}

function checkResult(action, result, instance) {
  if (!object(result) || !Object.keys(result).length) throw invalid();
  if (action === 'instances') return Array.isArray(result.instances);
  if (action === 'preflight' || action === 'preflight-probe') {
    return Array.isArray(result.checks) && typeof result.blocked === 'boolean';
  }
  if (action === 'plan') return object(result.plan) && text(result.fingerprint);
  if (action === 'start-first-run') return text(result.url) && (result.already_initialized === true || text(result.proof));
  if (!text(result.instance) || (instance && result.instance !== instance)) return false;
  switch (action) {
    case 'operation': return text(result.status) && text(result.stage);
    case 'doctor':
    case 'verify': return text(result.state) && object(result.checks);
    case 'storage':
    case 'cleanup-preview': return object(result.resources);
    case 'uninstall-preview': return text(result.fingerprint) && object(result.containers);
    case 'cleanup': return Array.isArray(result.removed) && text(result.state);
    case 'uninstall': return ['REMOVED', 'REMOVED_RUNTIME_DATA_PRESERVED'].includes(result.state);
    case 'stop': return result.state === 'STOPPED';
    case 'install':
    case 'start':
    case 'restart':
    case 'resume':
    case 'repair':
      if (result.state === 'VERIFICATION_INCOMPLETE') {
        throw invalid('Verification is incomplete. Review the instance in Manager before retrying.');
      }
      return ['READY', 'AWAITING_FIRST_RUN'].includes(result.state) && text(result.url);
    default: return false;
  }
}

/**
 * Start an action and follow it to a terminal state.
 *
 * Resolves with the dispatcher's own result object. Rejects with an Error carrying
 * `status` of `failed` or `cancelled` and the last snapshot for context.
 */
export async function run(name, body = {}, { onState, signal } = {}) {
  const id = await begin(name, body);
  return follow(id, { action: name, instance: body.instance, onState, signal });
}

export async function follow(operationId, { action, instance, onState, signal } = {}) {
  if (!text(operationId) || !text(action)) throw invalid();
  let wait = FIRST_POLL_MS;
  for (;;) {
    const snapshot = await api.operation(operationId);
    if (snapshot.id !== operationId || snapshot.action !== action ||
        !['running', 'failed', 'cancelled', 'succeeded'].includes(snapshot.status)) throw invalid();
    if (snapshot.status === 'succeeded' && (snapshot.error || !checkResult(action, snapshot.result, instance))) {
      throw invalid();
    }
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
      return snapshot.result;
    }

    if (signal?.aborted) throw new DOMException('Stopped watching. The operation may still be running.', 'AbortError');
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
