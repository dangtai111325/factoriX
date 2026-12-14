// Small, dependency-free view helpers.
//
// Everything is built with DOM nodes and `textContent`: installer output is operator data, never
// markup, so nothing from the dispatcher is ever parsed as HTML.

export function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = String(value);
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key === 'on') {
      for (const [event, handler] of Object.entries(value)) node.addEventListener(event, handler);
    } else if (key in node) node[key] = value;
    else node.setAttribute(key, value === true ? '' : String(value));
  }
  append(node, children);
  return node;
}

export function append(parent, children) {
  for (const child of [children].flat(4)) {
    if (child === null || child === undefined || child === false || child === '') continue;
    parent.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return parent;
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function mount(node, ...children) {
  clear(node);
  return append(node, children);
}

export function frag(...children) {
  return append(document.createDocumentFragment(), children);
}

// ---------------------------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------------------------

export function text(value, fallback = '—') {
  if (value === null || value === undefined) return fallback;
  const rendered = String(value).trim();
  return rendered === '' ? fallback : rendered;
}

export function bytes(value) {
  const size = Number(value);
  if (!Number.isFinite(size) || size < 0) return '—';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let index = 0;
  let scaled = size;
  while (scaled >= 1024 && index < units.length - 1) {
    scaled /= 1024;
    index += 1;
  }
  const digits = index === 0 || scaled >= 100 ? 0 : 1;
  return `${scaled.toFixed(digits)} ${units[index]}`;
}

export function timestamp(value) {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function list(value) {
  return Array.isArray(value) ? value : [];
}

export function bool(value) {
  return value === true;
}

// ---------------------------------------------------------------------------------------------
// Primitives
// ---------------------------------------------------------------------------------------------

export function pilot(kind) {
  const map = {
    running: 'ok',
    healthy: 'ok',
    pass: 'ok',
    stopped: 'idle',
    degraded: 'warn',
    warn: 'warn',
    failed: 'bad',
    fail: 'bad',
    unknown: 'idle',
  };
  return el('span', { class: `pilot pilot--${map[kind] || 'idle'}`, 'aria-hidden': 'true' });
}

export function statusChip(label, kind = 'unknown') {
  return el('span', { class: 'chip' }, [pilot(kind), text(label)]);
}

export function card({ title, note, children, actions } = {}) {
  const head =
    title || note || actions
      ? el('div', { class: 'card-head' }, [
          el('div', {}, [
            title ? el('div', { class: 'card-title', text: title }) : null,
            note ? el('div', { class: 'card-note', text: note }) : null,
          ]),
          actions || null,
        ])
      : null;
  return el('section', { class: 'card' }, [head, children]);
}

export function keyValues(entries) {
  const grid = el('div', { class: 'kv' });
  for (const entry of entries) {
    if (!entry) continue;
    const [key, value, options] = entry;
    grid.append(
      el('div', { class: 'kv-cell' }, [
        el('div', { class: 'kv-key', text: key }),
        el('div', {
          class: `kv-value${options && options.mono ? ' mono' : ''}`,
          text: text(value),
        }),
      ]),
    );
  }
  return grid;
}

export function table({ head = null, rows = [], caption = null } = {}) {
  const element = el('table', { class: 'table' });
  if (caption) element.append(el('caption', { text: caption }));
  if (head) {
    element.append(
      el(
        'thead',
        {},
        el(
          'tr',
          {},
          head.map((label) => el('th', { scope: 'col', text: label })),
        ),
      ),
    );
  }
  const body = el('tbody');
  for (const row of rows) {
    body.append(
      el(
        'tr',
        {},
        row.map((cell) => {
          if (cell && typeof cell === 'object') {
            return el(cell.tag || 'td', {
              class: cell.class || null,
              colspan: cell.colspan || null,
              text: text(cell.text),
            });
          }
          return el('td', { text: text(cell) });
        }),
      ),
    );
  }
  element.append(body);
  return element;
}

export function banner(kind, ...content) {
  return el('div', { class: `banner${kind ? ` banner--${kind}` : ''}` }, content);
}

/** Inline wait indicator for a read the console has not answered yet. It claims no progress. */
export function loading(message) {
  return el(
    'div',
    { class: 'op', dataset: { state: 'running' }, role: 'status', 'aria-live': 'polite' },
    [
      el('span', { class: 'pilot pilot--busy', 'aria-hidden': 'true' }),
      el('div', { class: 'op-text' }, [el('span', { class: 'op-meta', text: message })]),
    ],
  );
}

const GLYPHS = { pass: '✓', warn: '!', fail: '×', unknown: '·' };
const GLYPH_LABELS = { pass: 'passed', warn: 'warning', fail: 'failed', unknown: 'not reported' };

// `preflight::CheckResult` travels with SCREAMING_SNAKE statuses; the tone below only decides the
// glyph, and `blocked` from the dispatcher always wins over anything derived from these.
const STATUS_TONE = {
  PASS: 'pass',
  WARNING: 'warn',
  FIX_AVAILABLE: 'warn',
  BLOCKED: 'fail',
  NOT_VERIFIED: 'unknown',
  SKIPPED: 'unknown',
  OK: 'pass',
  WARN: 'warn',
  FAIL: 'fail',
  FAILED: 'fail',
  UNKNOWN: 'unknown',
};

export function checkTone(status) {
  return STATUS_TONE[String(status || '').toUpperCase()] || 'unknown';
}

export function normalizeChecks(raw) {
  return list(raw).map((entry, index) => {
    const item = entry && typeof entry === 'object' ? entry : {};
    const id = text(item.check_id || item.id || item.name, `check-${index + 1}`);
    const status = String(item.status || item.state || '').toUpperCase();
    const detail = [
      item.required === true ? 'required' : null,
      item.observed ? `observed ${item.observed}` : null,
      item.expected ? `expected ${item.expected}` : null,
      item.remediation ? `remedy ${item.remediation}` : null,
      item.source ? `source ${item.source}` : null,
    ]
      .filter(Boolean)
      .join(' · ');
    return {
      id,
      status,
      tone: checkTone(status),
      title: text(item.message || item.title || item.detail, id),
      detail,
      required: item.required === true,
    };
  });
}

export function checkList(checks) {
  const wrap = el('div', { class: 'checks' });
  if (!checks.length) {
    wrap.append(
      el('div', { class: 'check', dataset: { status: 'unknown' } }, [
        el('span', { class: 'check-glyph', 'aria-hidden': 'true', text: GLYPHS.unknown }),
        el('div', {}, [
          el('div', { class: 'check-title', text: 'The installer reported no individual checks.' }),
          el('div', {
            class: 'check-detail',
            text: 'Treat this as unverified until the action reports a result.',
          }),
        ]),
        el('span', { class: 'check-tag', text: 'unknown' }),
      ]),
    );
    return wrap;
  }
  for (const check of checks) {
    wrap.append(
      el('div', { class: 'check', dataset: { status: check.tone } }, [
        el('span', { class: 'check-glyph', 'aria-hidden': 'true', text: GLYPHS[check.tone] }),
        el('div', {}, [
          el('div', { class: 'check-title', text: check.title }),
          el('span', { class: 'visually-hidden', text: GLYPH_LABELS[check.tone] }),
          check.detail ? el('div', { class: 'check-detail', text: check.detail }) : null,
        ]),
        el('span', {
          class: `check-tag${check.required && check.tone !== 'pass' ? ' is-required' : ''}`,
          text: check.id,
        }),
      ]),
    );
  }
  return wrap;
}

export function fingerprint(value, label = 'Plan fingerprint') {
  return el('div', { class: 'fingerprint' }, [
    el('b', { text: `${label}:` }),
    el('span', { text: text(value) }),
  ]);
}

// ---------------------------------------------------------------------------------------------
// Feedback
// ---------------------------------------------------------------------------------------------

export function toast(message, kind = 'info') {
  const host = document.getElementById('toasts');
  if (!host) return;
  const node = el('div', { class: 'toast', dataset: { kind }, text: message });
  host.append(node);
  while (host.children.length > 4) host.removeChild(host.firstChild);
  setTimeout(() => node.remove(), kind === 'bad' ? 9000 : 6000);
}

export function confirmDialog({
  title,
  intro = null,
  items = [],
  note = null,
  confirmLabel = 'Continue',
  cancelLabel = 'Cancel',
  tone = 'primary',
  requireText = null,
  requireLabel = null,
}) {
  return new Promise((resolve) => {
    const dialog = el('dialog', { class: 'dialog' });
    const input = requireText
      ? el('input', {
          class: 'input mono',
          autocomplete: 'off',
          spellcheck: false,
          placeholder: requireText,
        })
      : null;
    const confirm = el('button', {
      class: `btn btn--${tone === 'danger' ? 'danger' : 'primary'}`,
      type: 'button',
      text: confirmLabel,
      disabled: Boolean(requireText),
    });

    if (input) {
      input.addEventListener('input', () => {
        confirm.disabled = input.value.trim() !== requireText;
      });
    }

    const close = (value) => {
      if (dialog.open) dialog.close();
      dialog.remove();
      resolve(value);
    };

    const cancelButton = el('button', {
      class: 'btn btn--quiet',
      type: 'button',
      text: cancelLabel,
      on: { click: () => close(null) },
    });
    confirm.addEventListener('click', () => close(true));
    dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      close(null);
    });

    const itemList = items.length
      ? el(
          'ul',
          { class: 'dialog-list' },
          items.map((item) =>
            el('li', {}, [
              el('span', { 'aria-hidden': 'true', text: '·' }),
              typeof item === 'string'
                ? el('span', { class: 'mono', text: item })
                : el('span', { class: item.mono ? 'mono' : null, text: item.text }),
            ]),
          ),
        )
      : null;

    dialog.append(
      el('div', { class: 'dialog-inner' }, [
        el('h2', { text: title }),
        intro ? el('p', { text: intro }) : null,
        itemList,
        requireText
          ? el('div', { class: 'field' }, [
              el('label', { for: 'confirm-text', text: requireLabel || `Type ${requireText} to confirm` }),
              input,
            ])
          : null,
        note ? banner(tone === 'danger' ? 'bad' : 'info', note) : null,
        el('div', { class: 'dialog-foot' }, [cancelButton, confirm]),
      ]),
    );
    if (input) input.id = 'confirm-text';

    document.body.append(dialog);
    dialog.showModal();
    if (input) input.focus();
    else confirm.focus();
  });
}

export function revealDialog({ title, label, value, note }) {
  return new Promise((resolve) => {
    const dialog = el('dialog', { class: 'dialog' });
    const close = () => {
      if (dialog.open) dialog.close();
      dialog.remove();
      resolve();
    };
    dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      close();
    });
    dialog.append(
      el('div', { class: 'dialog-inner' }, [
        el('h2', { text: title }),
        label ? el('p', { text: label }) : null,
        el('div', { class: 'fingerprint' }, [
          el('span', { class: 'mono', text: String(value) }),
          copyButton(value, 'Copy'),
        ]),
        note ? banner('warn', note) : null,
        el('div', { class: 'dialog-foot' }, [
          el('button', {
            class: 'btn btn--primary',
            type: 'button',
            text: 'Done',
            on: { click: close },
          }),
        ]),
      ]),
    );
    document.body.append(dialog);
    dialog.showModal();
    dialog.querySelector('button')?.focus();
  });
}

export async function copy(value) {
  const payload = String(value ?? '');
  try {
    await navigator.clipboard.writeText(payload);
    return true;
  } catch {
    // Clipboard API is unavailable on some plain-HTTP origins; fall through.
  }
  const scratch = el('textarea', { value: payload, readonly: true, class: 'visually-hidden' });
  document.body.append(scratch);
  scratch.select();
  let copied = false;
  try {
    copied = document.execCommand('copy');
  } catch {
    copied = false;
  }
  scratch.remove();
  return copied;
}

export function copyButton(value, label = 'Copy') {
  return el('button', {
    class: 'btn btn--quiet btn--sm',
    type: 'button',
    text: label,
    on: {
      click: async (event) => {
        const button = event.currentTarget;
        const copied = await copy(value);
        button.textContent = copied ? 'Copied' : 'Copy failed';
        setTimeout(() => {
          button.textContent = label;
        }, 1800);
      },
    },
  });
}
