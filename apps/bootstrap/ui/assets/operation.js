// Visible operation handling.
//
// Every change the operator asks for is shown as one strip: what is running, how long it has been
// running, and the terminal state the dispatcher actually reported. The strip is the only place a
// status appears, so a step can never look finished before the console says it is.

import { begin, cancel, clock, follow, formatElapsed, run } from './ops.js';
import { el, text } from './ui.js';

export function operationStrip(title, { cancellable = true, cancelBody = null } = {}) {
  let operationId = null;
  let elapsedMs = 0;
  let detail = 'starting';
  let cancellation = cancelBody || {};

  const pilotNode = el('span', { class: 'pilot pilot--busy', 'aria-hidden': 'true' });
  const titleNode = el('span', { class: 'op-title', text: title });
  const metaNode = el('span', { class: 'op-meta' });
  const sharingHint = el('span', {
    text: 'Check Docker Desktop for file sharing requests. Approve only update-control, update-secret and the five runtime-secrets files for this installation. Several prompts may appear.',
  });
  sharingHint.hidden = true;
  const cancelButton = cancellable
    ? el('button', { class: 'btn btn--quiet btn--sm', type: 'button', text: 'Cancel' })
    : null;

  const node = el(
    'div',
    { class: 'op', dataset: { state: 'running' }, role: 'status', 'aria-live': 'polite' },
    [
      pilotNode,
      el('div', { class: 'op-text' }, [titleNode, metaNode, sharingHint]),
      cancelButton ? el('div', { class: 'op-actions' }, cancelButton) : null,
    ],
  );

  const render = () => {
    const elapsed = formatElapsed(elapsedMs);
    metaNode.textContent = `${detail} · ${elapsed} elapsed`;
  };
  render();

  const stopClock = clock((measured) => {
    elapsedMs = measured;
    if (node.dataset.state === 'running') render();
  });

  const finish = (kind, message) => {
    stopClock();
    node.dataset.state = kind;
    pilotNode.className = `pilot pilot--${kind === 'succeeded' ? 'ok' : kind === 'cancelled' ? 'warn' : 'bad'}`;
    titleNode.textContent = title;
    detail = message || kind;
    metaNode.textContent = `${detail} · ${formatElapsed(elapsedMs)} elapsed`;
    sharingHint.hidden = true;
    cancelButton?.remove();
  };

  if (cancelButton) {
    cancelButton.disabled = true;
    cancelButton.addEventListener('click', async () => {
      if (!operationId || cancelButton.disabled || node.dataset.state !== 'running') return;
      cancelButton.disabled = true;
      cancelButton.textContent = 'Cancelling…';
      try {
        const answer = await cancel(operationId, cancellation);
        if (node.dataset.state !== 'running') return;
        const message = answer.answer?.message;
        if (answer.accepted === true) {
          cancelButton.textContent = 'Cancel accepted';
          detail = 'The installer will stop at the next safe step.';
        } else if (answer.accepted === false) {
          cancelButton.textContent = 'Cancellation closed';
          detail = message || 'This operation can no longer be cancelled.';
        } else {
          cancelButton.textContent = 'Awaiting confirmation';
          detail = message || 'The installer has not confirmed cancellation yet.';
        }
        if (answer.note) metaNode.title = answer.note;
      } catch (error) {
        if (node.dataset.state !== 'running') return;
        const finished = error.code === 'too_late';
        cancelButton.textContent = finished ? 'Cancellation closed' : 'Retry cancellation';
        cancelButton.disabled = finished;
        detail = finished ? 'The operation has already finished.' : error.message;
      }
      if (node.dataset.state === 'running') render();
    });
  }

  return {
    node,
    bind(id) {
      if (operationId || !id) return;
      operationId = id;
      if (cancelButton) cancelButton.disabled = false;
    },
    requestCancel() {
      if (cancelButton && !cancelButton.disabled) cancelButton.click();
    },
    setCancelBody(body) {
      cancellation = body || {};
    },
    /**
     * Show what the installer reports about the running step. `stage`, `status` and
     * `completed_steps` come from the core's own operation view; nothing is extrapolated.
     */
    progress(data) {
      if (!data || typeof data !== 'object' || node.dataset.state !== 'running') return;
      const stage = typeof data.stage === 'string' ? data.stage.trim() : '';
      const state =
        typeof data.status === 'string'
          ? data.status.trim()
          : typeof data.state === 'string'
            ? data.state.trim()
            : '';
      sharingHint.hidden = data.docker_sharing_hint !== true;
      const steps = data.completed_steps;
      const count = Array.isArray(steps)
        ? steps.length
        : steps !== null && steps !== '' && Number.isFinite(Number(steps))
          ? Number(steps)
          : null;
      const parts = [];
      if (stage) parts.push(stage);
      if (state && state !== 'running' && state !== 'in_progress') parts.push(state);
      if (count !== null) parts.push(`${count} step${count === 1 ? '' : 's'} completed`);
      if (Array.isArray(steps) && steps.length) {
        const last = steps[steps.length - 1];
        const label = typeof last === 'string' ? last : last && (last.title || last.message);
        if (label) parts.push(String(label));
      }
      if (!parts.length) return;
      detail = parts.join(' · ');
      render();
    },
    onState(snapshot) {
      if (snapshot.cancel_requested && node.dataset.state === 'running') {
        detail = 'Waiting for the installer to stop safely.';
        render();
      }
    },
    finish,
    stopClock,
  };
}

/**
 * Run an action and wait for the console's terminal state, showing a strip while it runs.
 *
 * Returns the dispatcher's own result object. On failure the strip keeps the dispatcher's message
 * and the error is rethrown, so the caller decides where the failure belongs on screen.
 */
export async function execute({
  host,
  name,
  body = {},
  title,
  cancellable = true,
  cancelBody = null,
  progress = null,
  onStrip = null,
}) {
  const canStop = cancellable && ['install', 'resume', 'repair', 'start', 'restart'].includes(name);
  const view = operationStrip(title, { cancellable: canStop, cancelBody });
  host.prepend(view.node);
  if (onStrip) onStrip(view);

  let id;
  try {
    id = await begin(name, body);
  } catch (error) {
    view.finish('failed', error.message);
    throw error;
  }

  view.bind(id);

  // Real progress, from the core's own operation view — the same action the operator could call
  // from a terminal. A poll that fails is not a verdict and never changes the strip's state.
  let ticks = null;
  if (progress) {
    let busy = false;
    const tick = async () => {
      if (busy || view.node.dataset.state !== 'running') return;
      busy = true;
      try {
        view.progress(await query(progress.action || 'operation', progress.body || {}));
      } catch {
        // Ignored on purpose: the run reports its own outcome.
      } finally {
        busy = false;
      }
    };
    ticks = setInterval(tick, progress.everyMs || 1500);
    setTimeout(tick, 300);
  }

  try {
    const result = await follow(id, { action: name, instance: body.instance, onState: view.onState });
    if (ticks) clearInterval(ticks);
    view.finish('succeeded', 'console reported success');
    return result;
  } catch (error) {
    if (ticks) clearInterval(ticks);
    if (error.status === 'cancelled') {
      view.finish('cancelled', error.message);
    } else {
      view.finish('failed', error.message);
    }
    throw error;
  }
}

/** Read-only load for a section: same real operation path, no strip, no cancel affordance. */
export async function query(name, body = {}) {
  return run(name, body);
}

/** Render a `log` array from a result, if the dispatcher returned one. */
export function logView(lines) {
  if (!Array.isArray(lines) || !lines.length) return null;
  const pre = el('pre', { class: 'log' });
  for (const line of lines) {
    const level = line && line.level ? String(line.level) : 'info';
    const message = typeof line === 'string' ? line : text(line.message, '');
    const node = el('span', { class: level === 'warn' || level === 'error' ? `lvl-${level}` : null });
    node.textContent = `${message}\n`;
    pre.append(node);
  }
  return pre;
}

/** Render a `steps` array from a result, if the dispatcher returned one. */
export function stepsView(steps) {
  if (!Array.isArray(steps) || !steps.length) return null;
  const wrap = el('div', { class: 'steps' });
  for (const step of steps) {
    const when = typeof step === 'string' ? '' : text(step.at || step.time || step.started_at, '');
    const message = typeof step === 'string' ? step : text(step.message || step.title || step.detail, '');
    wrap.append(
      el('div', { class: 'step' }, [
        el('span', { class: 'step-time', text: when || '—' }),
        el('span', { class: 'step-text', text: message }),
      ]),
    );
  }
  return wrap;
}

export function instanceId(instance) {
  if (!instance || typeof instance !== 'object') return '';
  return String(instance.id || instance.uuid || instance.instance_id || instance.instance || '');
}

export function instanceState(instance) {
  if (!instance || typeof instance !== 'object') return 'unknown';
  return String(instance.state || instance.status || 'unknown');
}

export function instanceLabel(instance) {
  if (!instance || typeof instance !== 'object') return 'Installation';
  return String(instance.label || instance.name || 'Installation');
}

export function instanceUrl(instance) {
  if (!instance || typeof instance !== 'object') return '';
  return String(instance.url || instance.http_url || '');
}
