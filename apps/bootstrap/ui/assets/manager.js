// Manager: the same console after the first installation.
//
// Every control maps to one console action and renders the installer's own answer. Destructive
// work is a preview first, and the confirm step sends the fingerprint that preview returned, so a
// stale preview cannot remove something that changed in between.

import {
  execute,
  instanceId,
  instanceLabel,
  instanceState,
  instanceUrl,
  logView,
  query,
  stepsView,
} from './operation.js';
import {
  banner,
  bytes,
  card,
  checkList,
  confirmDialog,
  copyButton,
  el,
  keyValues,
  list,
  loading,
  mount,
  normalizeChecks,
  pilot,
  text,
  timestamp,
  toast,
} from './ui.js';

const SECTIONS = [
  { key: 'overview', label: 'Overview' },
  { key: 'operations', label: 'Operations' },
  { key: 'health', label: 'Health' },
  { key: 'storage', label: 'Storage' },
  { key: 'remove', label: 'Remove' },
];

const STATE_COPY = {
  running: 'Running',
  ready: 'Ready',
  healthy: 'Healthy',
  stopped: 'Stopped',
  degraded: 'Degraded',
  installing: 'Installing',
  awaiting_first_run: 'Awaiting first run',
  AWAITING_FIRST_RUN: 'Awaiting first run',
  READY: 'Ready',
  STOPPED: 'Stopped',
  INSTALLING: 'Installing',
  RECOVERY_REQUIRED: 'Recovery required',
  VERIFICATION_INCOMPLETE: 'Verification incomplete',
  failed: 'Failed',
  unknown: 'Unknown',
};

export function createManager({ rail, stage, initialInstance = null, onNewInstall }) {
  const state = {
    instances: [],
    unavailable: [],
    loading: true,
    error: null,
    selected: initialInstance || '',
    section: 'overview',
    doctor: null,
    doctorError: null,
    doctorLoading: false,
    storage: null,
    storageError: null,
    storageLoading: false,
    verify: null,
    cleanup: null,
    lastRun: null,
    deleteData: false,
  };

  const current = () => state.instances.find((item) => instanceId(item) === state.selected) || null;

  function select(id) {
    if (state.selected === id) return;
    state.selected = id;
    state.section = 'overview';
    state.doctor = null;
    state.doctorError = null;
    state.storage = null;
    state.storageError = null;
    state.verify = null;
    state.cleanup = null;
    render();
  }

  async function refresh() {
    state.loading = true;
    render();
    try {
      const result = await query('instances', {});
      state.instances = list(result.instances);
      state.unavailable = list(result.unavailable);
      state.error = null;
      if (!state.instances.some((item) => instanceId(item) === state.selected)) {
        state.selected = state.instances.length ? instanceId(state.instances[0]) : '';
      }
    } catch (error) {
      state.error = error;
    } finally {
      state.loading = false;
      render();
    }
  }

  // -------------------------------------------------------------------------------------------
  // Rail
  // -------------------------------------------------------------------------------------------

  function renderRail() {
    const items = state.instances.map((item) => {
      const id = instanceId(item);
      const name = instanceState(item);
      return el(
        'button',
        {
          class: 'instance',
          type: 'button',
          'aria-current': id === state.selected ? 'true' : 'false',
          on: { click: () => select(id) },
        },
        [
          pilot(name),
          el('div', {}, [
            el('div', { class: 'instance-name', text: instanceLabel(item) }),
            el('div', {
              class: 'instance-meta',
              text: `${STATE_COPY[name] || name} · ${id.slice(0, 8)}`,
            }),
          ]),
        ],
      );
    });

    if (!items.length) {
      items.push(
        el('div', {
          class: 'rail-note',
          text: state.loading ? 'Reading installations…' : 'No installation reported yet.',
        }),
      );
    }

    mount(rail, [
      el('div', { class: 'rail-title', text: 'Installations' }),
      el('div', { class: 'instances' }, items),
      el('div', { class: 'rail-foot' }, [
        el('button', {
          class: 'btn btn--quiet btn--sm',
          type: 'button',
          text: 'New installation',
          on: { click: () => onNewInstall() },
        }),
        el('button', {
          class: 'btn btn--quiet btn--sm',
          type: 'button',
          text: 'Refresh',
          on: { click: () => refresh() },
        }),
      ]),
    ]);
  }

  // -------------------------------------------------------------------------------------------
  // Shared operations
  // -------------------------------------------------------------------------------------------

  let host = null;

  function operationHost() {
    host = el('div', { class: 'stack--tight', id: 'manager-host' });
    return host;
  }

  function brief(value) {
    if (value === null || value === undefined) return '—';
    if (typeof value === 'object') {
      try {
        return JSON.stringify(value);
      } catch {
        return '—';
      }
    }
    return String(value);
  }

  /**
   * Run one lifecycle action for the selected installation.
   *
   * The strip shows the installer's `stage`/`completed_steps` through the `operation` action, and
   * cancellation is queued cooperatively with the same instance id.
   */
  async function act(name, title, { body = {}, confirm = null } = {}) {
    const instance = current();
    if (!instance) return null;
    const id = instanceId(instance);
    if (!id) {
      toast('The installer reported an installation without an id.', 'bad');
      return null;
    }
    if (confirm && !(await confirmDialog(confirm))) return null;

    try {
      const result = await execute({
        host: host || stage,
        name,
        body: { instance: id, ...body },
        title,
        cancelBody: { instance: id },
        progress: { action: 'operation', body: { instance: id } },
      });
      const log = logView(result.log);
      if (log && host) host.append(log);
      const steps = stepsView(result.steps);
      if (steps && host) host.append(steps);
      state.lastRun = {
        title,
        state: text(result.state || result.status, 'completed'),
      };
      await refresh();
      return result;
    } catch (error) {
      toast(error.message, 'bad');
      return null;
    }
  }

  async function loadDoctor() {
    const instance = current();
    if (!instance || state.doctorLoading) return;
    state.doctorError = null;
    state.doctorLoading = true;
    render();
    try {
      state.doctor = await query('doctor', { instance: instanceId(instance) });
    } catch (error) {
      state.doctorError = error;
    } finally {
      state.doctorLoading = false;
      render();
    }
  }

  async function loadStorage() {
    const instance = current();
    if (!instance || state.storageLoading) return;
    state.storageError = null;
    state.storageLoading = true;
    render();
    try {
      state.storage = await query('storage', { instance: instanceId(instance) });
    } catch (error) {
      state.storageError = error;
    } finally {
      state.storageLoading = false;
      render();
    }
  }

  async function continueSetup(id, expectedUrl) {
    try {
      const result = await execute({
        host: host || stage,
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

  async function cleanupFlow() {
    const instance = current();
    if (!instance) return;
    let preview;
    try {
      preview = await query('cleanup-preview', { instance: instanceId(instance) });
    } catch (error) {
      toast(error.message, 'bad');
      return;
    }

    const owned = list(preview.resources);
    const protectedVolumes = list(preview.protected_volumes);
    const accepted = await confirmDialog({
      title: 'Clean up this installation?',
      intro:
        'The installer removes only resources it recorded as its own. Persistent volumes and anything it cannot prove it owns are kept.',
      items: [
        ...owned.map((item) => ({
          text: `removes ${typeof item === 'string' ? item : brief(item)}`,
        })),
        ...protectedVolumes.map((item) => ({ text: `keeps ${brief(item)}` })),
      ],
      note: text(preview.note, '') || 'The installer listed no cleanup candidates.',
      confirmLabel: 'Clean up',
      tone: 'danger',
    });
    if (!accepted) return;

    const result = await act('cleanup', 'Cleaning up');
    if (result) {
      state.cleanup = result;
      toast(`Cleanup reported ${text(result.state, 'no state')}.`, 'warn');
      render();
    }
  }

  async function uninstallFlow() {
    const instance = current();
    if (!instance) return;
    const id = instanceId(instance);
    let preview;
    try {
      preview = await query('uninstall-preview', { instance: id, delete_data: state.deleteData });
    } catch (error) {
      toast(error.message, 'bad');
      return;
    }

    const fingerprint = text(preview.fingerprint, '');
    const containers =
      preview.containers && typeof preview.containers === 'object'
        ? Object.keys(preview.containers)
        : [];
    const volumes = list(preview.volumes);
    const accepted = await confirmDialog({
      title: state.deleteData ? 'Remove this installation and its data?' : 'Remove this installation?',
      intro: state.deleteData
        ? 'Containers, the project network and the data volumes listed here are removed. This cannot be undone.'
        : 'Containers and the project network are removed. The data volumes listed here are kept.',
      items: [
        ...containers.map((service) => ({ text: `container ${service}` })),
        preview.network ? { text: `network ${brief(preview.network)}` } : null,
        ...volumes.map((volume) => ({
          text: `${state.deleteData ? 'deletes' : 'keeps'} volume ${brief(volume)}`,
        })),
      ].filter(Boolean),
      note: fingerprint ? `Plan fingerprint ${fingerprint}` : null,
      confirmLabel: state.deleteData ? 'Delete installation and data' : 'Remove installation',
      tone: 'danger',
      requireText: state.deleteData ? 'DELETE FACTORIX' : null,
      requireLabel: 'Type DELETE FACTORIX to confirm deletion of the data volumes',
    });
    if (!accepted) return;

    const body = { fingerprint };
    if (state.deleteData) body.confirm_delete = 'DELETE FACTORIX';

    const result = await act('uninstall', 'Removing the installation', { body });
    if (!result) return;
    state.deleteData = false;
    state.cleanup = null;
  }

  // -------------------------------------------------------------------------------------------
  // Sections
  // -------------------------------------------------------------------------------------------

  function overviewSection(instance) {
    const id = instanceId(instance);
    const url = instanceUrl(instance);
    const name = instanceState(instance);
    const body = el('div', { class: 'stack' });

    body.append(
      el('div', { class: 'plate' }, [
        el('div', { class: 'plate-top' }, [
          el('div', {}, [
            el('div', { class: 'plate-label', text: 'Installed appliance' }),
            el('div', { class: 'plate-title', text: instanceLabel(instance) }),
            el('div', { class: 'plate-sub', text: url || 'The installer reported no address.' }),
          ]),
          el('span', { class: 'chip' }, [pilot(name), text(STATE_COPY[name] || name)]),
        ]),
        el('div', { class: 'plate-id' }, [
          el('span', { text: 'UUID' }),
          el('span', { text: id || 'not reported' }),
          id ? copyButton(id, 'Copy') : null,
        ]),
      ]),
    );

    body.append(
      keyValues([
        ['State', STATE_COPY[name] || name],
        ['Address', url || '—', { mono: true }],
        text(instance.version, '') ? ['Release', text(instance.version), { mono: true }] : null,
        instance.agent_maintenance ? ['Agent maintenance', text(instance.agent_maintenance)] : null,
        instance.update_phase ? ['Software update', text(instance.update_phase).replaceAll('_', ' ')] : null,
        instance.update_time ? ['Last update activity', timestamp(instance.update_time)] : null,
        text(instance.project, '') ? ['Project', text(instance.project), { mono: true }] : null,
        text(instance.http_port, '') ? ['HTTP port', instance.http_port, { mono: true }] : null,
        text(instance.https_port, '') ? ['HTTPS port', instance.https_port, { mono: true }] : null,
        text(instance.created_at, '') ? ['Created', timestamp(instance.created_at)] : null,
      ]),
    );

    body.append(
      el('div', { class: 'row' }, [
        url && id && name.toLowerCase() === 'awaiting_first_run'
          ? el('button', { class: 'btn', type: 'button', text: 'Continue setup',
              on: { click: () => continueSetup(id, url) } })
          : url ? el('a', { class: 'btn', href: url, target: '_blank', rel: 'noopener noreferrer', text: 'Open FactoriX' }) : null,
      ]),
    );

    return body;
  }

  function operationsSection(instance) {
    const name = instanceState(instance);
    const body = el('div', { class: 'stack' });
    body.append(operationHost());

    const actions = [
      { name: 'start', title: 'Start', note: 'Bring the installation up on its recorded release.' },
      {
        name: 'stop',
        title: 'Stop',
        note: 'Stop every container. Data volumes stay.',
        confirm: {
          title: 'Stop this installation?',
          intro: 'Operators lose the appliance until it is started again. Data volumes are unaffected.',
          confirmLabel: 'Stop',
          tone: 'danger',
        },
      },
      {
        name: 'restart',
        title: 'Restart',
        note: 'Stop, then start the same release.',
        confirm: {
          title: 'Restart this installation?',
          intro: 'The appliance is briefly unreachable while its containers restart.',
          confirmLabel: 'Restart',
        },
      },
      {
        name: 'repair',
        title: 'Repair',
        note: 'Re-apply the recorded release package to this installation.',
        confirm: {
          title: 'Repair this installation?',
          intro: 'The installer reconciles this installation with its recorded release package. Persistent data is not touched.',
          confirmLabel: 'Repair',
        },
      },
      {
        name: 'verify',
        title: 'Verify',
        note: 'Check images, mounts, ports and runtime state against the confirmed release.',
      },
      {
        name: 'resume',
        title: 'Resume',
        note: 'Continue an installation that was interrupted.',
        confirm: {
          title: 'Resume the interrupted installation?',
          intro: 'The installer continues from its journal rather than starting over.',
          confirmLabel: 'Resume',
        },
      },
    ];

    const grid = el(
      'div',
      { class: 'action-grid' },
      actions.map((action) =>
        el(
          'button',
          {
            class: 'action',
            type: 'button',
            on: {
              click: async () => {
                const result = await act(action.name, action.title, { confirm: action.confirm });
                if (action.name === 'verify' && result) {
                  state.verify = result;
                  render();
                }
              },
            },
          },
          [el('strong', { text: action.title }), el('span', { text: action.note })],
        ),
      ),
    );

    body.append(
      card({
        title: 'Operating the installation',
        note: `Reported state: ${STATE_COPY[name] || name}. Each action is answered by the installer.`,
        children: grid,
      }),
    );

    if (state.verify) {
      const checks = normalizeChecks(state.verify.checks);
      body.append(
        card({
          title: 'Last verify',
          note: text(state.verify.state, 'The installer reported no verdict key.'),
          children: checks.length
            ? checkList(checks)
            : banner(
                'info',
                'The verify action returned a verdict but no per-check list, so none is shown here.',
              ),
        }),
      );
    }

    return body;
  }

  function healthSection() {
    const body = el('div', { class: 'stack' });
    body.append(operationHost());
    body.append(
      card({
        title: 'Diagnostics',
        note: 'The installer inspects owned containers, mounts, ports and the runtime. Read-only.',
        children: el('div', { class: 'row' }, [
          el('button', {
            class: 'btn',
            type: 'button',
            text: state.doctor ? 'Run diagnostics again' : 'Run diagnostics',
            disabled: state.doctorLoading,
            on: { click: () => loadDoctor() },
          }),
        ]),
      }),
    );

    if (state.doctorError) {
      body.append(
        banner('bad', [el('strong', { text: 'Diagnostics failed. ' }), state.doctorError.message]),
      );
    }

    if (state.doctor) {
      const checks = normalizeChecks(state.doctor.checks);
      body.append(
        keyValues([
          ['Verdict', text(state.doctor.state, 'not reported'), { mono: true }],
          ['Address', text(state.doctor.url, '—'), { mono: true }],
          ['Checks', String(checks.length), { mono: true }],
        ]),
      );
      if (checks.length) body.append(checkList(checks));
      else
        body.append(
          banner(
            'info',
            'Diagnostics return a verdict rather than a per-check list. The verdict above is what the installer computed.',
          ),
        );
      const log = logView(state.doctor.log);
      if (log) body.append(log);
    } else if (!state.doctorError) {
      body.append(
        banner('info', 'Diagnostics have not run in this window. Nothing is assumed until they do.'),
      );
    }

    return body;
  }

  function resourcesView(resources) {
    if (resources === null || resources === undefined) {
      return el('p', { class: 'card-note', text: 'The installer reported no owned resources.' });
    }
    if (Array.isArray(resources)) {
      if (!resources.length) {
        return el('p', { class: 'card-note', text: 'The installer reported no owned resources.' });
      }
      return el(
        'ul',
        { class: 'dialog-list' },
        resources.map((item) =>
          el('li', {}, [
            el('span', { 'aria-hidden': 'true', text: '·' }),
            el('span', { class: 'mono', text: brief(item) }),
          ]),
        ),
      );
    }
    if (typeof resources === 'object') {
      const entries = Object.entries(resources);
      if (!entries.length) {
        return el('p', { class: 'card-note', text: 'The installer reported no owned resources.' });
      }
      return keyValues(entries.map(([key, value]) => [key, brief(value), { mono: true }]));
    }
    return el('p', { class: 'card-note', text: brief(resources) });
  }

  function storageSection() {
    const body = el('div', { class: 'stack' });
    body.append(operationHost());

    if (state.cleanup) {
      body.append(
        banner(
          'info',
          `Last cleanup reported ${text(state.cleanup.state, 'no state')} and removed ${list(state.cleanup.removed).length} resource(s).`,
        ),
      );
    }

    if (state.storageError) {
      body.append(
        banner('bad', [el('strong', { text: 'Storage could not be read. ' }), state.storageError.message]),
      );
    }

    if (!state.storage && !state.storageError) {
      body.append(loading('Reading owned resources and available space…'));
    }

    if (state.storage) {
      const data = state.storage;
      body.append(
        keyValues([
          [
            'Estimated reclaimable',
            data.estimated_reclaimable === null || data.estimated_reclaimable === undefined
              ? 'not reported'
              : bytes(data.estimated_reclaimable),
          ],
          [
            'Docker reported',
            data.docker_logical_reclaimed === null || data.docker_logical_reclaimed === undefined
              ? 'not reported'
              : bytes(data.docker_logical_reclaimed),
          ],
          [
            'Host free-space delta',
            data.host_free_space_delta === null || data.host_free_space_delta === undefined
              ? 'not reported'
              : bytes(data.host_free_space_delta),
          ],
        ]),
      );

      if (text(data.note, '')) body.append(banner('info', text(data.note)));

      body.append(card({ title: 'Owned resources', children: resourcesView(data.resources) }));

      const protectedVolumes = list(data.protected_volumes);
      if (protectedVolumes.length) {
        body.append(
          card({
            title: 'Protected volumes',
            note: 'Never removed by cleanup.',
            children: resourcesView(protectedVolumes),
          }),
        );
      }

      const capacity = (free, total) =>
        Number.isFinite(free) && Number.isFinite(total) ? `${bytes(free)} free of ${bytes(total)}` : 'Unavailable';
      body.append(
        card({
          title: 'Available space',
          note: 'The Docker data disk may be separate from the host disk. Check Docker Desktop if its capacity is unavailable.',
          children: keyValues([
            ['Manager disk', capacity(data.host_available_bytes, data.host_capacity_bytes)],
            ['Docker data disk', capacity(data.docker_available_bytes, data.docker_capacity_bytes)],
          ]),
        }),
      );
    }

    body.append(
      card({
        title: 'Cleanup',
        note: 'A preview is always shown first. The installer decides what is eligible; this window does not.',
        children: el('div', { class: 'row' }, [
          el('button', {
            class: 'btn',
            type: 'button',
            text: 'Preview cleanup',
            disabled: !state.storage,
            on: { click: () => cleanupFlow() },
          }),
        ]),
      }),
    );

    return body;
  }

  function removeSection() {
    const body = el('div', { class: 'stack' });
    body.append(operationHost());
    body.append(
      banner(
        'warn',
        'Removal stops and deletes the containers and the project network for this installation. Data volumes are kept unless you choose to delete them here.',
      ),
    );

    body.append(
      el('label', { class: 'switch' }, [
        el('input', {
          type: 'checkbox',
          checked: state.deleteData,
          on: {
            change: (event) => {
              state.deleteData = event.target.checked;
              render();
            },
          },
        }),
        el('div', {}, [
          el('div', { class: 'choice-title', text: 'Also delete the data volumes' }),
          el('div', {
            class: 'choice-note',
            text: 'PostgreSQL, RabbitMQ and TDengine data for this installation are destroyed. This cannot be undone.',
          }),
        ]),
      ]),
    );

    body.append(
      el('div', { class: 'row' }, [
        el('button', {
          class: 'btn btn--danger',
          type: 'button',
          text: 'Preview removal',
          on: { click: () => uninstallFlow() },
        }),
      ]),
    );

    return body;
  }

  // -------------------------------------------------------------------------------------------
  // Render
  // -------------------------------------------------------------------------------------------

  function head(title, lead) {
    return el('header', { class: 'sheet-head' }, [
      el('p', { class: 'eyebrow' }, [el('span', { class: 'tick', 'aria-hidden': 'true' }), 'Manager']),
      el('h1', { text: title }),
      lead ? el('p', { class: 'lead', text: lead }) : null,
    ]);
  }

  function render() {
    renderRail();

    if (state.loading && !state.instances.length) {
      mount(
        stage,
        el('section', { class: 'sheet' }, [
          head('Installations'),
          el('div', { class: 'sheet-body' }, loading('Reading installations from the console…')),
        ]),
      );
      return;
    }

    if (state.error) {
      mount(
        stage,
        el('section', { class: 'sheet' }, [
          head('Installations'),
          banner('bad', [el('strong', { text: 'The console could not list installations. ' }), state.error.message]),
          el('div', { class: 'sheet-foot' }, [
            el('button', { class: 'btn', type: 'button', text: 'Retry', on: { click: () => refresh() } }),
          ]),
        ]),
      );
      return;
    }

    const instance = current();
    const problem = state.unavailable.length ? banner('bad', [
      el('strong', { text: 'Installation metadata unavailable. ' }),
      'Keep the affected directories and volumes. Restore the matching installation record and journal from a verified backup, then refresh. Affected IDs: ',
      el('span', { class: 'mono', text: state.unavailable.join(', ') }),
    ]) : null;
    if (!instance && problem) {
      mount(stage, el('section', { class: 'sheet' }, [
        head('Installations need recovery'), problem,
        el('button', { class: 'btn', type: 'button', text: 'Refresh', on: { click: () => refresh() } }),
      ]));
      return;
    }
    if (!instance) {
      mount(
        stage,
        el('section', { class: 'sheet' }, [
          head(
            'No installation on this machine',
            'The console reports nothing it manages. Run the setup wizard to place one; nothing exists until it does.',
          ),
          el('div', { class: 'empty' }, [
            el('span', { text: 'A new installation starts with machine checks and a verified plan.' }),
            el('button', {
              class: 'btn btn--primary',
              type: 'button',
              text: 'Start setup',
              on: { click: () => onNewInstall() },
            }),
          ]),
        ]),
      );
      return;
    }

    const body = el('div', { class: 'sheet-body' });
    if (problem) body.append(problem);
    if (state.lastRun) {
      body.append(
        banner(
          'info',
          `Last action: ${state.lastRun.title} — the installer reported ${state.lastRun.state}.`,
        ),
      );
    }
    body.append(
      el(
        'div',
        { class: 'segmented', role: 'tablist', 'aria-label': 'Manager sections' },
        SECTIONS.map((section) =>
          el('button', {
            type: 'button',
            role: 'tab',
            'aria-selected': state.section === section.key ? 'true' : 'false',
            text: section.label,
            on: {
              click: () => {
                if (state.section === section.key) return;
                state.section = section.key;
                render();
                if (section.key === 'storage' && !state.storage) loadStorage();
                if (section.key === 'health' && !state.doctor && !state.doctorError) loadDoctor();
              },
            },
          }),
        ),
      ),
    );

    switch (state.section) {
      case 'operations':
        body.append(operationsSection(instance));
        break;
      case 'health':
        body.append(healthSection());
        break;
      case 'storage':
        body.append(storageSection());
        break;
      case 'remove':
        body.append(removeSection());
        break;
      default:
        body.append(overviewSection(instance));
    }

    const id = instanceId(instance);
    mount(
      stage,
      el('section', { class: 'sheet' }, [
        el('header', { class: 'sheet-head' }, [
          el('p', { class: 'eyebrow' }, [
            el('span', { class: 'tick', 'aria-hidden': 'true' }),
            'Manager',
            ' · ',
            el('span', { text: id || 'installation' }),
          ]),
          el('h1', { text: instanceLabel(instance) }),
          el('p', {
            class: 'lead',
            text: 'Start, repair, verify and eventually remove this installation. Every result below is the installer’s.',
          }),
        ]),
        body,
      ]),
    );
  }

  function start() {
    state.section = 'overview';
    refresh();
  }

  return { start, render, refresh };
}
