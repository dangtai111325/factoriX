// First-run wizard: environment → placement → review → install → handover.
//
// The wizard never decides an outcome. `preflight` decides whether the machine can host the
// appliance, `plan` decides what the installer will do and returns the fingerprint, and `install`
// runs the plan the installer itself stored. The browser only chooses settings and shows answers.

import { execute, instanceId, query } from './operation.js';
import {
  banner,
  card,
  checkList,
  copyButton,
  el,
  keyValues,
  list,
  loading,
  mount,
  normalizeChecks,
  pilot,
  text,
  toast,
} from './ui.js';

const STATIONS = [
  { key: 'environment', index: '01', label: 'Environment', state: 'Machine checks' },
  { key: 'placement', index: '02', label: 'Placement', state: 'Name, access, ports' },
  { key: 'review', index: '03', label: 'Review', state: 'Verified plan' },
  { key: 'install', index: '04', label: 'Install', state: 'Run the plan' },
  { key: 'handover', index: '05', label: 'Handover', state: 'Sign in' },
];

const MODES = ['local_only', 'lan_https', 'lan_http_advanced'];

const MODE_COPY = {
  local_only: {
    title: 'This machine only',
    note: 'Reachable from the host running it. The safest default for a first installation.',
  },
  lan_https: {
    title: 'Plant network, HTTPS',
    note: 'Reachable from other machines over TLS, using a certificate for the host name you enter.',
  },
  lan_http_advanced: {
    title: 'Plant network, plain HTTP',
    note: 'Unencrypted. Only for a segregated commissioning network, and it has to be acknowledged.',
  },
};

export function createWizard({ rail, stage, onManager, onRestart }) {
  const state = {
    station: 0,
    preflight: null,
    preflightLoading: false,
    preflightError: null,
    probed: false,
    settings: defaultSettings(),
    errors: {},
    plan: null,
    planLoading: false,
    planError: null,
    installStarted: false,
    installed: null,
    installError: null,
    cancelInstall: null,
    notice: null,
  };

  function defaultSettings() {
    // Mirrors infrastructure/distribution/defaults.json; the installer remains authoritative and
    // will refuse a port or mode it cannot honour.
    return {
      schema_version: 1,
      label: 'FactoriX installation',
      access_mode: 'local_only',
      http_port: 8080,
      https_port: 8443,
      restart_policy: 'unless-stopped',
    };
  }

  // -------------------------------------------------------------------------------------------
  // Rail
  // -------------------------------------------------------------------------------------------

  function railState(index) {
    if (index < state.station) return 'done';
    if (index === state.station) return state.installError || state.planError ? 'failed' : 'active';
    return 'pending';
  }

  function renderRail() {
    const items = STATIONS.map((station, index) =>
      el('li', { class: 'station', dataset: { state: railState(index) } }, [
        el('span', {
          class: 'station-node',
          'aria-hidden': 'true',
          text: index < state.station ? '✓' : station.index,
        }),
        el('div', {}, [
          el('span', { class: 'station-label', text: station.label }),
          el('span', { class: 'station-state', text: railState(index) }),
        ]),
      ]),
    );

    mount(rail, [
      el('div', { class: 'rail-title', text: 'Installation' }),
      el('ol', { class: 'stations' }, items),
      el('div', { class: 'rail-foot' }, [
        el('div', {
          class: 'rail-note',
          text: 'Nothing is written to this machine until the install step runs the verified plan.',
        }),
        el('div', { class: 'rail-note' }, [
          'Console stays local. ',
          el('button', {
            class: 'btn btn--quiet btn--sm',
            type: 'button',
            text: 'Manage instead',
            on: { click: () => onManager() },
          }),
        ]),
      ]),
    ]);
  }

  // -------------------------------------------------------------------------------------------
  // Sheets
  // -------------------------------------------------------------------------------------------

  function sheet({ index, title, lead, body, footer }) {
    return el('section', { class: 'sheet', 'aria-labelledby': `sheet-title-${index}` }, [
      el('header', { class: 'sheet-head' }, [
        el('p', { class: 'eyebrow' }, [
          el('span', { class: 'tick', 'aria-hidden': 'true' }),
          `Station ${STATIONS[index].index} of ${String(STATIONS.length).padStart(2, '0')}`,
          ' · ',
          STATIONS[index].label,
        ]),
        el('h1', { id: `sheet-title-${index}`, text: title }),
        lead ? el('p', { class: 'lead', text: lead }) : null,
      ]),
      body,
      footer ? el('footer', { class: 'sheet-foot' }, footer) : null,
    ]);
  }

  function blocked() {
    const preflight = state.preflight;
    if (!preflight) return true;
    if (typeof preflight.blocked === 'boolean') return preflight.blocked;
    // Mirrors `preflight::blocked` when the flag is absent: BLOCKED always blocks, and a required
    // check that could not be verified blocks until it can be.
    return list(preflight.checks).some((check) => {
      const status = String((check && check.status) || '').toUpperCase();
      const required = Boolean(check && check.required === true);
      if (status === 'BLOCKED' || status === 'FAIL' || status === 'FAILED') return true;
      return required && ['FIX_AVAILABLE', 'NOT_VERIFIED', 'SKIPPED'].includes(status);
    });
  }

  // -------------------------------------------------------------------------------------------
  // Station 01 — environment
  // -------------------------------------------------------------------------------------------

  async function loadPreflight(action = 'preflight') {
    state.preflightLoading = true;
    state.preflightError = null;
    render();
    try {
      const result = await execute({
        host: document.getElementById('environment-host'),
        name: action,
        body: {},
        title: action === 'preflight-probe' ? 'Probing this machine' : 'Reading machine checks',
      });
      state.preflight = result;
      if (action === 'preflight-probe') state.probed = result?.active_probe?.status === 'PASS';
    } catch (error) {
      state.preflightError = error;
    } finally {
      state.preflightLoading = false;
      render();
    }
  }

  function environmentSheet() {
    const body = el('div', { class: 'sheet-body' });

    if (!state.preflight && !state.preflightLoading && !state.preflightError) {
      body.append(
        banner(
          'info',
          el('span', {}, [
            el('strong', { text: 'Before anything is written. ' }),
            'The installer checks the Docker daemon, architecture and free space on this machine. It is read-only.',
          ]),
        ),
      );
    }

    if (state.preflightError) {
      body.append(
        banner('bad', [
          el('strong', { text: 'Preflight did not complete. ' }),
          state.preflightError.message,
        ]),
      );
    }

    if (state.preflight) {
      if (state.preflight.package_profile === 'online') {
        body.append(
          banner(
            'info',
            'After you confirm the plan, Setup downloads the exact pinned PostgreSQL, RabbitMQ and TDengine images from their official Docker Hub repositories. No dependency image is bundled; first-run network access and permission under applicable vendor terms are required. A failed download stops before provisioning; later failures can be retried with the same ZIP after fixing access.',
          ),
        );
      }
      if (state.preflight.active_probe?.status === 'SKIPPED') {
        body.append(
          banner(
            'info',
            'Active probe skipped. ' + (state.preflight.active_probe.reason || 'No verified local probe image is available.'),
          ),
        );
      }
      const checks = normalizeChecks(state.preflight.checks);
      const failing = checks.filter((check) => check.tone === 'fail').length;
      const warning = checks.filter((check) => check.tone === 'warn').length;
      body.append(
        el('div', { class: 'row' }, [
          el('span', { class: 'chip' }, [pilot(blocked() ? 'bad' : 'ok'), blocked() ? 'Blocked' : 'Ready']),
          el('span', {
            class: 'card-note',
            text: `${checks.length} checks · ${failing} failed · ${warning} warnings`,
          }),
        ]),
      );
      body.append(checkList(checks));
      if (blocked()) {
        body.append(
          banner(
            'bad',
            'The installer reported this machine cannot host the appliance yet. Resolve the required checks, then re-run them.',
          ),
        );
      }
    }

    const host = el('div', { class: 'stack--tight', id: 'environment-host' });
    body.append(host);

    const footer = [
      el('button', {
        class: 'btn btn--quiet',
        type: 'button',
        text: !state.preflight && !state.preflightError
          ? 'Probe this machine'
          : state.probed
            ? 'Probe again'
            : 'Probe this machine',
        disabled: state.preflightLoading,
        on: { click: () => loadPreflight('preflight-probe') },
      }),
      el('div', { class: 'spacer' }),
      el('button', {
        class: 'btn btn--primary',
        type: 'button',
        text: 'Continue',
        disabled: state.preflightLoading || blocked(),
        on: {
          click: () => {
            state.station = 1;
            render();
          },
        },
      }),
    ];

    return sheet({
      index: 0,
      title: 'Environment',
      lead: 'The installer confirms this machine can host FactoriX before it plans anything. Nothing is written during this step.',
      body,
      footer,
    });
  }

  // -------------------------------------------------------------------------------------------
  // Station 02 — placement
  // -------------------------------------------------------------------------------------------

  function updateSetting(key, value) {
    state.settings[key] = value;
    if (state.errors[key]) {
      delete state.errors[key];
      renderErrors();
    }
  }

  let errorSlot = null;
  function renderErrors() {
    if (!errorSlot) return;
    const previous = errorSlot.querySelectorAll('.field-error');
    for (const node of previous) node.remove();
    for (const [key, message] of Object.entries(state.errors)) {
      const control = errorSlot.querySelector(`[data-field="${key}"]`);
      if (!control) continue;
      control.append(el('div', { class: 'field-error', text: message }));
    }
    const summary = errorSlot.querySelector('[data-summary]');
    if (summary) {
      const count = Object.keys(state.errors).length;
      summary.textContent = count ? `${count} field${count === 1 ? '' : 's'} need attention.` : '';
      summary.hidden = count === 0;
    }
  }

  function input({ id, value, mono, maxlength, placeholder, onInput, inputmode }) {
    return el('input', {
      id,
      class: `input${mono ? ' mono' : ''}`,
      type: 'text',
      value: value === undefined || value === null ? '' : String(value),
      maxlength: maxlength || null,
      placeholder: placeholder || null,
      inputmode: inputmode || null,
      autocomplete: 'off',
      spellcheck: false,
      on: {
        input: (event) => onInput(event.target.value),
      },
    });
  }

  function field({ id, key, label, hint, control }) {
    return el('div', { class: 'field', dataset: { field: key || id } }, [
      el('label', { for: id, text: label }),
      control,
      hint ? el('div', { class: 'field-hint', text: hint }) : null,
    ]);
  }

  function placementSheet() {
    const settings = state.settings;
    const lanVisible = settings.access_mode !== 'local_only';

    const modeChoices = el(
      'div',
      { class: 'choices', role: 'radiogroup', 'aria-label': 'How the appliance is reached' },
      MODES.map((mode) => {
        const copy = MODE_COPY[mode];
        return el('label', { class: 'choice' }, [
          el('input', {
            type: 'radio',
            name: 'access_mode',
            value: mode,
            checked: settings.access_mode === mode,
            on: {
              change: () => {
                updateSetting('access_mode', mode);
                render();
              },
            },
          }),
          el('div', {}, [
            el('div', { class: 'choice-title', text: copy.title }),
            el('div', { class: 'choice-note', text: copy.note }),
          ]),
        ]);
      }),
    );

    const hostField = field({
      id: 'lan_host',
      label: 'Host name',
      hint: 'The name clients on the plant network will use, for example factorix-01.plant.lan.',
      control: input({
        id: 'lan_host',
        value: settings.lan_host,
        maxlength: 253,
        onInput: (value) => updateSetting('lan_host', value),
      }),
    });

    const ipField = field({
      id: 'lan_ip',
      label: 'IPv4 address',
      hint: 'The address this host holds on that network. The installer binds only to it.',
      control: input({
        id: 'lan_ip',
        value: settings.lan_ip,
        inputmode: 'decimal',
        placeholder: '192.168.10.20',
        onInput: (value) => updateSetting('lan_ip', value),
      }),
    });

    const subnetField = field({
      id: 'subnet',
      label: 'Subnet (optional)',
      hint: 'CIDR of the network allowed to reach the appliance, for example 192.168.10.0/24.',
      control: input({
        id: 'subnet',
        value: settings.subnet,
        inputmode: 'decimal',
        placeholder: '192.168.10.0/24',
        onInput: (value) => updateSetting('subnet', value),
      }),
    });

    const ack = el('label', { class: 'switch', dataset: { field: 'allow_lan_http_demo_ack' } }, [
      el('input', {
        type: 'checkbox',
        checked: settings.allow_lan_http_demo_ack === true,
        on: {
          change: (event) =>
            updateSetting('allow_lan_http_demo_ack', event.target.checked || undefined),
        },
      }),
      el('div', {}, [
        el('div', { class: 'choice-title', text: 'I accept unencrypted traffic on the plant network' }),
        el('div', {
          class: 'choice-note',
          text: 'Credentials and telemetry would travel in clear text on this network. Use it only on a segregated commissioning segment.',
        }),
      ]),
    ]);

    const restart = el(
      'select',
      {
        id: 'restart_policy',
        class: 'input',
        on: { change: (event) => updateSetting('restart_policy', event.target.value) },
      },
      [
        el('option', {
          value: 'unless-stopped',
          text: 'Restart automatically unless stopped (recommended)',
          selected: settings.restart_policy === 'unless-stopped',
        }),
        el('option', {
          value: 'no',
          text: 'Do not restart automatically',
          selected: settings.restart_policy === 'no',
        }),
      ],
    );

    const form = el('div', { class: 'form' }, [
      field({
        id: 'label',
        label: 'Installation name',
        hint: 'Shown in the appliance and in this console. Up to 120 characters.',
        control: input({
          id: 'label',
          value: settings.label,
          maxlength: 120,
          placeholder: 'Line 1 — packaging hall',
          onInput: (value) => updateSetting('label', value),
        }),
      }),
      el('div', { class: 'field' }, [
        el('span', { class: 'field-label', text: 'Reach' }),
        modeChoices,
      ]),
      lanVisible
        ? el('div', { class: 'field-row' }, [hostField, ipField, subnetField])
        : null,
      settings.access_mode === 'lan_http_advanced' ? ack : null,
      el('div', { class: 'field-row' }, [
        field({
          id: 'http_port',
          label: 'HTTP port',
          hint: 'Between 1024 and 65535.',
          control: input({
            id: 'http_port',
            value: settings.http_port,
            inputmode: 'numeric',
            onInput: (value) => updateSetting('http_port', value.replace(/[^0-9]/g, '')),
          }),
        }),
        field({
          id: 'https_port',
          label: 'HTTPS port',
          hint: 'Used when the appliance serves TLS.',
          control: input({
            id: 'https_port',
            value: settings.https_port,
            inputmode: 'numeric',
            onInput: (value) => updateSetting('https_port', value.replace(/[^0-9]/g, '')),
          }),
        }),
        field({
          id: 'restart_policy',
          label: 'If the machine restarts',
          hint: 'Applies to every container in this installation.',
          control: restart,
        }),
      ]),
    ]);

    errorSlot = form;
    const summary = el('div', { class: 'field-error', dataset: { summary: '' }, hidden: true });
    form.prepend(summary);

    const body = el('div', { class: 'sheet-body' }, [
      form,
      banner(
        'info',
        'The installer validates these values again. Ports already in use are reported in the next step, not silently changed.',
      ),
    ]);

    const footer = [
      el('button', {
        class: 'btn btn--quiet',
        type: 'button',
        text: 'Back',
        on: {
          click: () => {
            state.station = 0;
            render();
          },
        },
      }),
      el('div', { class: 'spacer' }),
      el('button', {
        class: 'btn btn--primary',
        type: 'button',
        text: 'Verify plan',
        on: {
          click: () => {
            state.errors = validate(state.settings);
            if (Object.keys(state.errors).length) {
              renderErrors();
              const first = Object.keys(state.errors)[0];
              form.querySelector(`[data-field="${first}"] input, [data-field="${first}"] select`)?.focus();
              return;
            }
            state.station = 2;
            state.plan = null;
            state.planError = null;
            render();
          },
        },
      }),
    ];

    queueMicrotask(renderErrors);
    return sheet({
      index: 1,
      title: 'Placement',
      lead: 'Where this installation lives and how operators reach it. These are the only settings the plan is built from.',
      body,
      footer,
    });
  }

  /**
   * The exact settings object from infrastructure/distribution/configuration.schema.json:
   * `additionalProperties: false`, so optional keys are omitted rather than sent empty, ports are
   * integers, and the plain-HTTP acknowledgement only appears when it is actually true.
   */
  function settingsPayload() {
    const settings = state.settings;
    const payload = {
      schema_version: 1,
      label: String(settings.label || '').trim(),
      access_mode: settings.access_mode,
      http_port: Number(settings.http_port),
      https_port: Number(settings.https_port),
      restart_policy: settings.restart_policy,
    };
    if (settings.access_mode !== 'local_only') {
      payload.lan_host = String(settings.lan_host || '').trim();
      payload.lan_ip = String(settings.lan_ip || '').trim();
      const subnet = String(settings.subnet || '').trim();
      if (subnet) payload.subnet = subnet;
    }
    if (settings.access_mode === 'lan_http_advanced' && settings.allow_lan_http_demo_ack === true) {
      payload.allow_lan_http_demo_ack = true;
    }
    return payload;
  }

  function validate(settings) {
    const errors = {};
    const label = String(settings.label || '').trim();
    if (!label) errors.label = 'Give this installation a name.';
    else if (label.length > 120) errors.label = 'Keep the name to 120 characters or fewer.';

    if (!MODES.includes(settings.access_mode)) errors.access_mode = 'Choose how the appliance is reached.';

    for (const [key, name] of [
      ['http_port', 'HTTP port'],
      ['https_port', 'HTTPS port'],
    ]) {
      const value = Number(settings[key]);
      if (!Number.isInteger(value) || value < 1024 || value > 65535) {
        errors[key] = `${name} must be a whole number from 1024 to 65535.`;
      }
    }
    if (Number(settings.http_port) === Number(settings.https_port) && !errors.http_port) {
      errors.https_port = 'Use a different port from HTTP.';
    }

    if (settings.access_mode !== 'local_only') {
      if (!String(settings.lan_host || '').trim()) errors.lan_host = 'Enter the host name clients will use.';
      const ip = String(settings.lan_ip || '').trim();
      if (!ip) errors.lan_ip = 'Enter the IPv4 address this host holds.';
      else if (!/^(\d{1,3}\.){3}\d{1,3}$/.test(ip) || ip.split('.').some((part) => Number(part) > 255)) {
        errors.lan_ip = 'Enter a valid IPv4 address, for example 192.168.10.20.';
      }
    }

    if (
      settings.access_mode === 'lan_http_advanced' &&
      settings.allow_lan_http_demo_ack !== true
    ) {
      errors.allow_lan_http_demo_ack = 'Plain HTTP on the plant network has to be acknowledged.';
    }

    if (!['unless-stopped', 'no'].includes(settings.restart_policy)) {
      errors.restart_policy = 'Choose what happens when the machine restarts.';
    }

    return errors;
  }

  // -------------------------------------------------------------------------------------------
  // Station 03 — review
  // -------------------------------------------------------------------------------------------

  async function loadPlan() {
    state.planLoading = true;
    state.planError = null;
    render();
    try {
      const result = await execute({
        host: document.getElementById('plan-host'),
        name: 'plan',
        body: { settings: settingsPayload() },
        title: 'Verifying the plan',
      });
      state.plan = result;
    } catch (error) {
      state.planError = error;
    } finally {
      state.planLoading = false;
      render();
    }
  }

  function planHandle() {
    if (!state.plan || typeof state.plan !== 'object') return '';
    const inner = state.plan.plan;
    if (inner && typeof inner === 'object' && inner.id) return String(inner.id);
    if (state.plan.id) return String(state.plan.id);
    return '';
  }

  function planFingerprint(plan) {
    if (!plan || typeof plan !== 'object') return '';
    return text(plan.fingerprint || plan.plan_fingerprint, '');
  }

  function scalar(value) {
    if (value === null || value === undefined) return null;
    if (typeof value === 'boolean') return value ? 'yes' : 'no';
    if (typeof value === 'number') return String(value);
    if (typeof value === 'string') return value.trim() === '' ? '—' : value;
    return null;
  }

  function humanize(key) {
    const words = String(key).replace(/[_-]+/g, ' ').trim();
    return words.charAt(0).toUpperCase() + words.slice(1);
  }

  function renderPlan(plan) {
    const wrap = el('div', { class: 'stack--tight' });
    if (plan === null || plan === undefined) {
      wrap.append(el('p', { class: 'card-note', text: 'The installer returned no plan detail.' }));
      return wrap;
    }
    if (typeof plan !== 'object') {
      wrap.append(el('p', { class: 'card-note', text: text(plan) }));
      return wrap;
    }
    const pairs = [];
    for (const [key, value] of Object.entries(plan)) {
      if (scalar(value) !== null) {
        pairs.push([humanize(key), scalar(value)]);
        continue;
      }
      if (Array.isArray(value) && value.every((item) => scalar(item) !== null)) {
        wrap.append(
          card({
            title: humanize(key),
            children: el(
              'ul',
              { class: 'dialog-list' },
              value.map((item) =>
                el('li', {}, [
                  el('span', { 'aria-hidden': 'true', text: '·' }),
                  el('span', { text: text(item) }),
                ]),
              ),
            ),
          }),
        );
        continue;
      }
      if (Array.isArray(value) && value.every((item) => item && typeof item === 'object')) {
        const columns = [...new Set(value.flatMap((item) => Object.keys(item)))].slice(0, 5);
        const detail = el('table', { class: 'table' });
        detail.append(
          el('thead', {}, el('tr', {}, columns.map((column) => el('th', { scope: 'col', text: humanize(column) })))),
        );
        const rows = el('tbody');
        for (const item of value) {
          rows.append(
            el('tr', {}, columns.map((column) => el('td', { text: text(scalar(item[column]) ?? item[column] ?? '') }))),
          );
        }
        detail.append(rows);
        wrap.append(card({ title: humanize(key), children: detail }));
        continue;
      }
      if (value && typeof value === 'object') {
        const nested = Object.entries(value)
          .map(([nestedKey, nestedValue]) => [humanize(nestedKey), scalar(nestedValue)])
          .filter(([, rendered]) => rendered !== null);
        if (nested.length) {
          wrap.append(card({ title: humanize(key), children: keyValues(nested) }));
        }
      }
    }
    if (pairs.length) wrap.prepend(keyValues(pairs));
    return wrap;
  }

  function reviewSheet() {
    const body = el('div', { class: 'sheet-body' });
    const unique = planFingerprint(state.plan);

    if (state.planError) {
      body.append(
        banner('bad', [
          el('strong', { text: 'The plan could not be verified. ' }),
          state.planError.message,
        ]),
      );
    }

    if (state.plan) {
      if (unique) {
        body.append(
          el('div', { class: 'row' }, [
            el('div', { class: 'fingerprint' }, [
              el('b', { text: 'Verified plan:' }),
              el('span', { text: unique }),
            ]),
            copyButton(unique, 'Copy'),
          ]),
        );
      }
      body.append(renderPlan(state.plan.plan));
      if (state.preflight?.package_profile === 'online') {
        body.append(banner('info', [
          el('strong', { text: 'Internal Demo · Third-party software. ' }),
          'Install this plan confirms that you have reviewed licenses/THIRD-PARTY-NOTICES.txt and accept the applicable terms for PostgreSQL, RabbitMQ and TDengine 3.4.3.9. Setup uses their official images.',
        ]));
      }
      body.append(
        banner(
          'info',
          'The installer holds this verified plan in this console process. Installation uses that stored plan; if anything on the machine changes the plan no longer matches and the install is refused instead of improvised.',
        ),
      );
    }

    body.append(
      card({
        title: 'Requested settings',
        note: 'What this window asked for. The installer may report a resolved value in the plan above.',
        children: keyValues([
          ['Name', state.settings.label],
          ['Reach', modeTitle(state.settings.access_mode)],
          ['HTTP port', state.settings.http_port, { mono: true }],
          ['HTTPS port', state.settings.https_port, { mono: true }],
          state.settings.lan_host ? ['Host name', state.settings.lan_host, { mono: true }] : null,
          state.settings.lan_ip ? ['IPv4 address', state.settings.lan_ip, { mono: true }] : null,
          state.settings.subnet ? ['Subnet', state.settings.subnet, { mono: true }] : null,
          ['Restart policy', state.settings.restart_policy === 'no' ? 'Do not restart' : 'Restart unless stopped'],
        ]),
      }),
    );

    body.append(el('div', { class: 'stack--tight', id: 'plan-host' }));

    const footer = [
      el('button', {
        class: 'btn btn--quiet',
        type: 'button',
        text: 'Back',
        on: {
          click: () => {
            state.station = 1;
            render();
          },
        },
      }),
      el('button', {
        class: 'btn btn--quiet',
        type: 'button',
        text: 'Re-verify',
        disabled: state.planLoading,
        on: { click: () => loadPlan() },
      }),
      el('div', { class: 'spacer' }),
      el('button', {
        class: 'btn btn--primary',
        type: 'button',
        text: 'Install this plan',
        disabled: state.planLoading || !unique,
        on: {
          click: () => {
            state.station = 3;
            state.installStarted = false;
            state.installError = null;
            render();
          },
        },
      }),
    ];

    return sheet({
      index: 2,
      title: 'Review',
      lead: 'What the installer will do, hashed into one fingerprint. Installation is refused if the plan on the machine no longer matches.',
      body,
      footer,
    });
  }

  function modeTitle(mode) {
    return (MODE_COPY[mode] && MODE_COPY[mode].title) || text(mode);
  }

  // -------------------------------------------------------------------------------------------
  // Station 04 — install
  // -------------------------------------------------------------------------------------------

  async function runInstall() {
    if (state.installStarted) return;
    state.installStarted = true;
    state.installError = null;
    const host = document.getElementById('install-host');
    if (!host) return;
    const handle = planHandle();
    try {
      const result = await execute({
        host,
        name: 'install',
        body: { fingerprint: planFingerprint(state.plan) },
        title: 'Installing',
        // Before an instance exists the plan's own id is the handle the core understands, for both
        // the progress view and the cooperative cancel.
        cancelBody: handle ? { instance: handle } : {},
        progress: handle ? { action: 'operation', body: { instance: handle } } : null,
        onStrip: (view) => {
          state.cancelInstall = () => view.requestCancel();
        },
      });
      // The install action answers with the state and address; the console's installation list is
      // where the label, project and ports live. Add that detail when it is available.
      const installed = result || {};
      state.installed = installed;
      if (instanceId(installed)) {
        try {
          const listed = await query('instances', {});
          const match = list(listed.instances).find(
            (item) => instanceId(item) === instanceId(installed),
          );
          if (match) state.installed = { ...installed, ...match };
        } catch {
          // The install result stands on its own; this only adds detail.
        }
      }
      state.station = 4;
      render();
    } catch (error) {
      state.installError = error;
      render();
    }
  }

  function installSheet() {
    const body = el('div', { class: 'sheet-body' });
    body.append(el('div', { class: 'stack--tight', id: 'install-host' }));

    if (state.installError) {
      body.append(
        banner('bad', [
          el('strong', { text: 'The installation did not finish. ' }),
          state.installError.message,
        ]),
      );
      body.append(
        banner(
          'warn',
          'The installer reported the failure above and keeps nothing running. If it already created files for this installation, open the Manager and resume it rather than starting a new one.',
        ),
      );
    }

    if (!state.installStarted) body.append(loading('Starting the installation…'));

    const footer = [
      state.installError
        ? el('button', {
            class: 'btn',
            type: 'button',
            text: 'Review the plan again',
            on: {
              click: () => {
                state.station = 2;
                state.plan = null;
                state.planError = null;
                state.installStarted = false;
                state.installError = null;
                render();
              },
            },
          })
        : el('button', {
            class: 'btn btn--quiet',
            type: 'button',
            text: 'Cancel installation',
            disabled: false,
            on: {
              click: async () => {
                if (state.cancelInstall) state.cancelInstall();
                else toast('No installation is running to cancel.', 'warn');
              },
            },
          }),
      el('div', { class: 'spacer' }),
      el('button', {
        class: 'btn btn--primary',
        type: 'button',
        text: 'Continue to handover',
        disabled: !state.installed,
        on: {
          click: () => {
            state.station = 4;
            render();
          },
        },
      }),
    ];

    queueMicrotask(runInstall);
    return sheet({
      index: 3,
      title: 'Install',
      lead: 'The installer applies the verified plan. Each container, volume and network is created by the installer; this window only reports what it is told.',
      body,
      footer,
    });
  }

  // -------------------------------------------------------------------------------------------
  // Station 05 — handover
  // -------------------------------------------------------------------------------------------

  async function continueSetup(id, expectedUrl) {
    try {
      const result = await execute({
        host: document.getElementById('handover-host') || document.getElementById('main'),
        name: 'start-first-run',
        body: { instance: id },
        title: 'Authorizing first-run setup',
      });
      if (result.url !== expectedUrl) throw new Error('The installation address changed. Reopen Manager and retry.');
      const target = new URL(expectedUrl);
      if (target.username || target.password || target.pathname !== '/' || target.search || target.hash
        || !(target.protocol === 'https:' || (target.protocol === 'http:' && target.hostname === '127.0.0.1'))) {
        throw new Error('First-run setup requires local-only HTTP or verified HTTPS.');
      }
      if (result.already_initialized === true) {
        window.location.replace(target.href);
        return;
      }
      if (typeof result.proof !== 'string' || !/^v1\.[1-9][0-9]{0,10}\.[0-9a-f]{32}\.[0-9a-f]{64}$/.test(result.proof)) {
        throw new Error('First-run setup authorization was unavailable. Retry in Manager.');
      }
      target.pathname = '/setup';
      target.hash = 'first-run=' + result.proof;
      window.location.replace(target.href);
    } catch (error) {
      toast(error.message, 'bad');
    }
  }

  function handoverSheet() {
    const whole = state.installed || {};
    const url = text(whole.url, '');
    const id = instanceId(whole);
    const runtime = text(whole.state, 'unknown');
    const label = text(whole.label, state.settings.label);
    const body = el('div', { class: 'sheet-body' });

    body.append(
      el('div', { class: 'plate' }, [
        el('div', { class: 'plate-top' }, [
          el('div', {}, [
            el('div', { class: 'plate-label', text: 'Installed appliance' }),
            el('div', { class: 'plate-title', text: label }),
            el('div', { class: 'plate-sub', text: url || 'The installer reported no address.' }),
          ]),
          el('span', { class: 'chip' }, [pilot(runtime), text(runtime)]),
        ]),
        el('div', { class: 'plate-id' }, [
          el('span', { text: 'UUID' }),
          el('span', { text: id || 'not reported' }),
          copyButton(id, 'Copy'),
        ]),
      ]),
    );

    body.append(
      keyValues([
        ['State', runtime],
        ['Address', url || '—', { mono: true }],
        whole.release || whole.version ? ['Release', whole.release || whole.version, { mono: true }] : null,
        whole.manager_path ? ['Manager launcher', whole.manager_path, { mono: true }] : null,
        whole.project ? ['Project', whole.project, { mono: true }] : null,
      ]),
    );

    body.append(
      card({
        title: 'Next',
        children: el('ol', { class: 'dialog-list' }, [
          el('li', {}, [el('span', { 'aria-hidden': 'true', text: '1' }), el('span', { text: 'Choose Continue setup to create the first administrator.' })]),
          el('li', {}, [el('span', { 'aria-hidden': 'true', text: '2' }), el('span', { text: 'Confirm the appliance reports healthy, then point collectors at the plant network.' })]),
          el('li', {}, [el('span', { 'aria-hidden': 'true', text: '3' }), el('span', { text: 'Keep this console for start, stop, repair and removal; it can be closed at any time.' })]),
        ]),
      }),
    );

    body.append(el('div', { class: 'stack--tight', id: 'handover-host' }));

    const footer = [
      url && id && runtime === 'AWAITING_FIRST_RUN'
        ? el('button', { class: 'btn', type: 'button', text: 'Continue setup',
            on: { click: () => continueSetup(id, url) } })
        : url ? el('a', { class: 'btn', href: url, target: '_blank', rel: 'noopener noreferrer', text: 'Open FactoriX' }) : null,
      el('div', { class: 'spacer' }),
      el('button', {
        class: 'btn btn--quiet',
        type: 'button',
        text: 'Install another',
        on: { click: () => onRestart() },
      }),
      el('button', {
        class: 'btn btn--primary',
        type: 'button',
        text: 'Open Manager',
        on: { click: () => onManager(id) },
      }),
    ];

    return sheet({
      index: 4,
      title: 'Handover',
      lead: 'The appliance is installed. Continue setup here to create the first administrator.',
      body,
      footer,
    });
  }

  // -------------------------------------------------------------------------------------------
  // Render
  // -------------------------------------------------------------------------------------------

  function render() {
    renderRail();
    let content;
    switch (state.station) {
      case 0:
        content = environmentSheet();
        break;
      case 1:
        content = placementSheet();
        break;
      case 2:
        content = reviewSheet();
        break;
      case 3:
        content = installSheet();
        break;
      default:
        content = handoverSheet();
    }
    mount(stage, content);
    if (state.station === 0 && !state.preflight && !state.preflightLoading && !state.preflightError) {
      loadPreflight();
    }
    if (state.station === 2 && !state.plan && !state.planLoading && !state.planError) {
      loadPlan();
    }
  }

  function start() {
    state.station = 0;
    state.preflight = null;
    state.preflightError = null;
    state.plan = null;
    state.planError = null;
    state.installed = null;
    state.installError = null;
    state.installStarted = false;
    render();
  }

  return { start, render, railState };
}
