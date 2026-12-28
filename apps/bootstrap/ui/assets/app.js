// Shell: authorize the window, then route between Setup and Manager.
//
// The handoff code arrives in the URL fragment, is exchanged once over POST, and is immediately
// removed with `history.replaceState` — so the address bar, history and any later reload carry no
// secret, and a second window cannot reuse the link.

import * as api from './api.js';
import { createManager } from './manager.js';
import { query } from './operation.js';
import { banner, el, mount, toast } from './ui.js';
import { createWizard } from './wizard.js';

const rail = document.getElementById('rail');
const stage = document.getElementById('main');
const surfaceName = document.getElementById('surface-name');
const sessionChip = document.getElementById('session-chip');
const sessionLabel = document.getElementById('session-label');
const packageChip = document.getElementById('package-chip');
const footerOrigin = document.getElementById('footer-origin');
const footerVersion = document.getElementById('footer-version');

const shell = {
  session: null,
  surface: 'setup',
  wizard: null,
  manager: null,
  wizardStarted: false,
  authorized: false,
};

function handoffCode() {
  const raw = location.hash.replace(/^#/, '');
  if (!raw) return '';
  const params = new URLSearchParams(raw);
  return params.get('handoff') || '';
}

function hashSurface() {
  const raw = location.hash.replace(/^#\/?/, '');
  if (raw.startsWith('manager')) return 'manager';
  if (raw.startsWith('setup')) return 'setup';
  return null;
}

function setRoute(surface, { replace = false } = {}) {
  const target = `#/${surface}`;
  if (location.hash === target) return;
  if (replace) history.replaceState(null, '', target);
  else location.hash = target;
}

function setSurfaceLabel(surface) {
  surfaceName.textContent = surface === 'manager' ? 'Manager' : 'Setup';
  document.title = surface === 'manager' ? 'FactoriX Manager' : 'FactoriX Setup';
  sessionChip.hidden = false;
  sessionLabel.textContent = 'Local session';
}

// ---------------------------------------------------------------------------------------------
// States that are not a surface
// ---------------------------------------------------------------------------------------------

function renderLocked({ reason = null } = {}) {
  mount(rail, [
    el('div', { class: 'rail-title', text: 'Console' }),
    el('div', { class: 'rail-note', text: 'This window is not authorized yet.' }),
  ]);
  surfaceName.textContent = 'Setup';
  sessionChip.hidden = true;

  const accepted = [el('p', { text: 'The console is running on this machine, but it only accepts changes from the window it opened.' })];
  if (reason) {
    accepted.push(
      banner('bad', [el('strong', { text: 'That link was not accepted. ' }), reason.message]),
    );
  }

  mount(
    stage,
    el('div', { class: 'boot' }, [
      el('h1', { text: 'This window is not authorized' }),
      ...accepted,
      el('p', { text: 'Start the console again from this machine. It prints a single-use link, or opens one for you:' }),
      el('code', { text: 'factorixctl  ·  Setup-Windows.exe' }),
      el('p', {
        class: 'card-note',
        text: 'On a remote host, forward the console port and open the link it printed. The link authorizes one window and then stops working.',
      }),
    ]),
  );
}

function renderUnreachable(error) {
  mount(rail, [
    el('div', { class: 'rail-title', text: 'Console' }),
    el('div', { class: 'rail-note', text: 'The console is not answering.' }),
  ]);
  sessionChip.hidden = true;
  mount(
    stage,
    el('div', { class: 'boot' }, [
      el('h1', { text: 'The console stopped answering' }),
      el('p', { text: error.message }),
      el('p', {
        class: 'card-note',
        text: 'Nothing is left running in the background. Start the console again to continue setup or management.',
      }),
      el('div', { class: 'row' }, [
        el('button', {
          class: 'btn',
          type: 'button',
          text: 'Try again',
          on: { click: () => location.reload() },
        }),
      ]),
    ]),
  );
}

function showSurface(surface) {
  shell.surface = surface;
  setSurfaceLabel(surface);
  setRoute(surface, { replace: true });

  if (surface === 'manager') {
    if (!shell.manager) {
      shell.manager = createManager({
        rail,
        stage,
        initialInstance: null,
        onNewInstall: () => {
          shell.surface = 'setup';
          showSurface('setup');
        },
      });
    }
    surfaceName.textContent = 'Manager';
    document.title = 'FactoriX Manager';
    shell.manager.render();
    shell.manager.refresh();
    return;
  }

  if (!shell.wizard) {
    shell.wizard = createWizard({
      rail,
      stage,
      onManager: (instanceId) => {
        if (shell.manager) shell.manager = null;
        shell.manager = createManager({
          rail,
          stage,
          initialInstance: instanceId || null,
          onNewInstall: () => {
            shell.wizard = null;
            shell.wizardStarted = false;
            showSurface('setup');
          },
        });
        showSurface('manager');
      },
      onRestart: () => {
        shell.wizard = null;
        shell.wizardStarted = false;
        showSurface('setup');
      },
    });
  }

  if (!shell.wizardStarted) {
    shell.wizardStarted = true;
    shell.wizard.start();
  } else {
    shell.wizard.render();
  }
}

// ---------------------------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------------------------

async function boot() {
  api.configure({
    unauthorized: (error) => {
      if (shell.authorized === false && shell.locked) return;
      shell.authorized = false;
      shell.locked = true;
      toast(error.message, 'bad');
      renderLocked({ reason: error });
    },
  });

  let handoffFailure = null;
  const code = handoffCode();
  if (code) {
    try {
      await api.handoff(code);
    } catch (error) {
      handoffFailure = error;
    } finally {
      // Drop the code from the address bar and from this history entry, whether it worked or not.
      history.replaceState(null, '', location.pathname + location.search);
    }
  }

  let session;
  try {
    session = await api.session();
  } catch (error) {
    renderUnreachable(error);
    return;
  }

  if (session.csrf_cookie) api.configure({ csrfCookieName: session.csrf_cookie });
  shell.session = session;

  if (session.package) {
    packageChip.hidden = false;
    packageChip.textContent = session.package;
    packageChip.title = session.package;
  }
  if (session.origin) footerOrigin.textContent = session.origin.replace('http://', '');
  if (session.version) footerVersion.textContent = `FactoriX Setup ${session.version}`;

  if (!session.authenticated) {
    renderLocked({ reason: handoffFailure });
    return;
  }
  shell.authorized = true;

  let instances = [];
  let incomplete = false;
  try {
    const result = await query('instances', {});
    instances = Array.isArray(result.instances) ? result.instances : [];
    incomplete = Array.isArray(result.unavailable) && result.unavailable.length > 0;
  } catch (error) {
    renderUnreachable(error);
    return;
  }

  const requested = hashSurface();
  const surface = incomplete ? 'manager' : requested || (instances.length ? 'manager' : 'setup');
  showSurface(surface);
}

window.addEventListener('hashchange', () => {
  if (!shell.authorized) return;
  const requested = hashSurface();
  if (!requested || requested === shell.surface) return;
  showSurface(requested);
});

boot();
