import test from 'node:test';
import assert from 'node:assert/strict';
import {
  INSTALL_TIMELINE,
  SOFTWARE_UPDATE_PHASES,
  SOFTWARE_UPDATES_ENDPOINTS,
  appendLocalHistory,
  buildApplyPayload,
  canApplyUpdate,
  canCheckUpdates,
  checkedResultAge,
  compactHistory,
  describePhase,
  describeUpdateStatus,
  displayReleaseNotes,
  installTimelineIndex,
  isAdministratorRole,
  isBusyPhase,
  isInstallPhase,
  isTerminalPhase,
  isTransientConnectionError,
  normalizePhase,
  normalizeStatus,
  shouldPollStatus,
  versionLabel,
  type SoftwareUpdateStatus,
} from '../src/features/softwareUpdates/model';

test('release notes preserve plain text, including literal HTML', () => {
  assert.equal(displayReleaseNotes('# FactoriX\nRevision `abc`.\n## Notes\nA#1 <b>test</b>'),
    'FactoriX\nRevision abc.\nNotes\nA#1 <b>test</b>');
});

function status(overrides: Partial<SoftwareUpdateStatus> = {}): SoftwareUpdateStatus {
  return {
    managed: true,
    agent_online: true,
    current_version: '1.0.0',
    current_commit: 'abc123',
    phase: 'idle',
    ...overrides,
  };
}

test('a different running image never inherits a release verdict or an install recommendation', () => {
  const mismatch = { running_commit: '1'.repeat(40), current_commit: '2'.repeat(40) };
  const installed = status({ ...mismatch, phase: 'up_to_date' });
  assert.match(describeUpdateStatus(installed).label, /Installed release/);
  assert.doesNotMatch(describeUpdateStatus(installed).description, /running the latest/i);
  assert.equal(describeUpdateStatus(installed).tone, 'warning');
  assert.match(describeUpdateStatus(installed).description, /Manager/);
  const history = appendLocalHistory([], installed);
  const [row] = compactHistory({ ...installed, history });
  assert.equal(row.label, 'Installed release checked');
  assert.equal(row.tone, 'neutral');
  assert.equal(compactHistory(status({ history }))[0].label, 'Up to date');
  assert.equal(canApplyUpdate(installed), false);
  const available = status({ ...mismatch, phase: 'available', plan_id: 'p', release_id: 'r' });
  assert.match(describeUpdateStatus(available).description, /disabled/);
  assert.equal(canApplyUpdate(available), false);
  for (const phase of SOFTWARE_UPDATE_PHASES) {
    assert.deepEqual(describeUpdateStatus(status({ phase })), describePhase(phase));
    if (phase !== 'available' && phase !== 'up_to_date') {
      assert.deepEqual(describeUpdateStatus(status({ ...mismatch, phase })), describePhase(phase));
    }
  }
});

test('software update contract paths and apply payload are exact', () => {
  assert.equal(SOFTWARE_UPDATES_ENDPOINTS.status, '/api/software-updates/status');
  assert.equal(SOFTWARE_UPDATES_ENDPOINTS.check, '/api/software-updates/check');
  assert.equal(SOFTWARE_UPDATES_ENDPOINTS.apply, '/api/software-updates/apply');
  assert.deepEqual(buildApplyPayload({ release_id: ' rel-2 ', plan_id: ' plan-7 ' }), {
    release_id: 'rel-2',
    plan_id: 'plan-7',
    confirm_downtime: true,
  });
  assert.equal(buildApplyPayload({ release_id: 'rel-2' }), null);
  assert.equal(buildApplyPayload({ release_id: ' ', plan_id: 'plan-7' }), null);
});

test('administrator role guard and lowercase phase normalization', () => {
  assert.equal(isAdministratorRole('ADMINISTRATOR'), true);
  assert.equal(isAdministratorRole('Administrator'), true);
  assert.equal(isAdministratorRole('ENGINEER'), false);
  assert.equal(isAdministratorRole(null), false);
  assert.equal(isAdministratorRole(undefined), false);

  for (const phase of SOFTWARE_UPDATE_PHASES) {
    assert.equal(normalizePhase(phase), phase);
    assert.equal(normalizePhase(phase.toUpperCase()), phase);
  }
  assert.equal(normalizePhase(''), 'idle');
  assert.equal(normalizePhase(null), 'idle');
  const normalized = normalizeStatus({
    ...status(),
    phase: 'RESTARTING' as SoftwareUpdateStatus['phase'],
    managed: 1 as unknown as boolean,
    agent_online: 0 as unknown as boolean,
  });
  assert.equal(normalized.phase, 'restarting');
  assert.equal(normalized.managed, true);
  assert.equal(normalized.agent_online, false);
});

test('busy and terminal phases drive operation polling', () => {
  const busy = ['checking', 'downloading', 'verifying', 'preparing', 'applying', 'restarting'];
  for (const phase of busy) {
    assert.equal(isBusyPhase(phase), true, `${phase} should be busy`);
    assert.equal(isTerminalPhase(phase), false, `${phase} should not be terminal`);
  }
  const terminal = ['idle', 'available', 'up_to_date', 'committed', 'rolled_back', 'failed', 'manual_recovery_required'];
  for (const phase of terminal) {
    assert.equal(isBusyPhase(phase), false, `${phase} should not be busy`);
    assert.equal(isTerminalPhase(phase), true, `${phase} should be terminal`);
  }
  for (const phase of ['downloading', 'verifying', 'preparing', 'applying', 'restarting']) {
    assert.equal(isInstallPhase(phase), true);
  }
  assert.equal(isInstallPhase('available'), false);
  assert.equal(installTimelineIndex('restarting'), INSTALL_TIMELINE.indexOf('restarting'));

  assert.equal(shouldPollStatus(status({ phase: 'applying' }), false), true);
  assert.equal(shouldPollStatus(status({ phase: 'available' }), true), true);
  assert.equal(shouldPollStatus(status({ phase: 'available' }), false), false);
  assert.equal(shouldPollStatus(null, true), true);
  assert.equal(shouldPollStatus(null, false), false);
});

test('check/apply availability refuses unmanaged, offline, busy and incomplete states', () => {
  assert.equal(canCheckUpdates(status()), true);
  assert.equal(canCheckUpdates(status({ managed: false })), false);
  assert.equal(canCheckUpdates(status({ agent_online: false })), false);
  assert.equal(canCheckUpdates(status({ phase: 'checking' })), false);
  assert.equal(canCheckUpdates(status({ phase: 'manual_recovery_required' })), false);
  assert.equal(canCheckUpdates(status({ phase: 'failed' })), true);

  const available = status({ phase: 'available', target_version: '2.0.0', release_id: 'rel-2', plan_id: 'plan-7' });
  assert.equal(canApplyUpdate(available), true);
  assert.equal(canApplyUpdate({ ...available, running_commit: 'a'.repeat(40) }), false);
  assert.equal(canApplyUpdate({ ...available, managed: false }), false);
  assert.equal(canApplyUpdate({ ...available, agent_online: false }), false);
  assert.equal(canApplyUpdate({ ...available, plan_id: '' }), false);
  assert.equal(canApplyUpdate(status({ phase: 'downloading' })), false);
  assert.equal(canApplyUpdate(status({ phase: 'idle' })), false);
});

test('transient connection errors trigger retry/reconnect, API errors do not', () => {
  assert.equal(isTransientConnectionError({ status: 0 }), true);
  assert.equal(isTransientConnectionError({ status: 502 }), true);
  assert.equal(isTransientConnectionError({ status: 503 }), true);
  assert.equal(isTransientConnectionError({ status: 504 }), true);
  assert.equal(isTransientConnectionError({ code: 'NETWORK' }), true);
  assert.equal(isTransientConnectionError(new TypeError('Failed to fetch')), true);
  assert.equal(isTransientConnectionError({ status: 409, code: 'CONFLICT' }), false);
  assert.equal(isTransientConnectionError({ status: 403, code: 'FORBIDDEN' }), false);
  assert.equal(isTransientConnectionError(new Error('backend rejected')), false);
  assert.equal(isTransientConnectionError(null), false);
});

test('phase presentation covers every contract phase', () => {
  for (const phase of SOFTWARE_UPDATE_PHASES) {
    const info = describePhase(phase);
    assert.ok(info.label.length > 0, `${phase} label`);
    assert.ok(info.description.length > 0, `${phase} description`);
    assert.equal(info.busy, isBusyPhase(phase), `${phase} busy flag`);
  }
  assert.equal(describePhase('available').tone, 'info');
  assert.equal(describePhase('committed').tone, 'good');
  assert.equal(describePhase('failed').tone, 'error');
  assert.equal(describePhase('manual_recovery_required').tone, 'error');
  assert.equal(describePhase('DOWNLOADING').busy, true);
  assert.equal(versionLabel('2.0.0'), 'v2.0.0');
  assert.equal(versionLabel('v2.0.0'), 'v2.0.0');
  assert.equal(versionLabel('  '), null);
});

test('optional reported history renders compact normalized rows', () => {
  assert.deepEqual(compactHistory(status(), 5), []);
  const rows = compactHistory(
    status({
      history: [
        {
          phase: 'COMMITTED',
          target_version: '2.0.0',
          operation_id: 'op-1',
          message: 'Updated cleanly',
          updated_at: '2026-12-16T10:00:00Z',
        },
        {
          status: 'rolled_back',
          version: '2.0.0',
          error: 'Post-start health check failed',
          timestamp: '2026-12-15T10:00:00Z',
        },
        { phase: 'failed', release_id: 'rel-9' },
      ],
    }),
    2,
  );
  assert.equal(rows.length, 2);
  assert.equal(rows[0].phase, 'committed');
  assert.equal(rows[0].label, 'Update installed');
  assert.equal(rows[0].tone, 'good');
  assert.equal(rows[0].version, '2.0.0');
  assert.equal(rows[0].detail, 'Updated cleanly');
  assert.equal(rows[0].timestamp, '2026-12-16T10:00:00Z');
  assert.equal(rows[0].id, 'op-1');
  assert.equal(rows[1].phase, 'rolled_back');
  assert.equal(rows[1].detail, 'Post-start health check failed');
  assert.equal(rows[1].id, 'rolled_back-2026-12-15T10:00:00Z');
});

test('local history records meaningful status transitions compactly', () => {
  assert.deepEqual(appendLocalHistory([], status({ phase: 'idle' }), 5), []);
  let history = appendLocalHistory([], status({ phase: 'checking', operation_id: 'op-1', updated_at: '2026-12-16T10:00:00Z' }), 5);
  history = appendLocalHistory(
    history,
    status({ phase: 'checking', operation_id: 'op-1', updated_at: '2026-12-16T10:00:02Z' }),
    5,
  );
  assert.equal(history.length, 1);
  history = appendLocalHistory(
    history,
    status({
      phase: 'available',
      operation_id: 'op-1',
      target_version: '2.0.0',
      release_id: 'rel-2',
      plan_id: 'plan-7',
      release_notes: 'Fixes and improvements',
    }),
    5,
  );
  history = appendLocalHistory(history, status({ phase: 'committed', target_version: '2.0.0' }), 5);
  history = appendLocalHistory(history, status({ phase: 'failed', target_version: '2.0.0', error: 'boom' }), 5);
  history = appendLocalHistory(history, status({ phase: 'rolled_back', target_version: '2.0.0' }), 5);
  history = appendLocalHistory(history, status({ phase: 'up_to_date' }), 5);
  assert.deepEqual(
    history.map((entry) => entry.phase),
    ['up_to_date', 'rolled_back', 'failed', 'committed', 'available'],
  );
  assert.equal(history[4].target_version, '2.0.0');
  assert.equal(history[4].release_id, 'rel-2');
  assert.equal(history[4].release_notes, 'Fixes and improvements');
});

test('only completed release checks age, refresh never renews the stored timestamp', () => {
  const saved = { phase: 'available' as const, updated_at: '2026-01-01T10:00:00Z' };
  const time = Date.parse(saved.updated_at);
  assert.equal(checkedResultAge(saved, time), 'Checked less than a minute ago');
  assert.equal(checkedResultAge(saved, time + 300000), 'Checked 5 min ago');
  assert.equal(checkedResultAge({ ...saved, phase: 'up_to_date' }, time + 7200000), 'Checked 2 h ago');
  assert.equal(checkedResultAge({ ...saved, phase: 'committed' }, time), null);
  assert.equal(checkedResultAge({ phase: 'up_to_date' }, time), 'Check time unknown');
  assert.match(checkedResultAge(saved, time - 120000) || '', /ahead/);
});
