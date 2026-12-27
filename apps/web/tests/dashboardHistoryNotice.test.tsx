import React from 'react';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { historyNotice } from '../src/features/dashboard/runtime/historyNotice';
import { DashboardHistoryNotice } from '../src/features/dashboard/components/DashboardHeading';
import { DataFreshnessIndicator } from '../src/features/dashboard/components/controls';
import { summarizeFreshness } from '../src/features/dashboard/runtime/freshness';
import { Footnote, FOOTNOTE_H } from '../src/features/dashboard/widgets/shared';
import { historyNotes, operatorNote } from '../src/features/dashboard/widgets/data';
import { BUILTIN_TOKENS } from '../src/features/dashboard/theme';

const raw = { status: 'OK', fidelity: 'operational_full', downsampled: false, truncated: false, next_cursor: null };
const active = { refs: 1, data: raw, error: null };
const snapshot = { ...raw, fidelity: 'model_snapshots' };

test('all live samples can be fresh while several retained history requests have limitations', () => {
  const message = historyNotice([
    active,
    { ...active, refs: 2, data: snapshot },
    { ...active, data: { ...raw, status: 'ERROR' } },
    { ...active, data: null, error: 'Query failed' },
    { ...active, data: { ...raw, status: 'NO_DATA' } },
    { ...active, data: { ...raw, fidelity: 'postgres_fallback', downsampled: true, next_cursor: 'next' } },
    { ...active, data: { ...snapshot, truncated: true, status: 'PARTIAL' } },
    { ...active, refs: 0, data: snapshot },
  ]);
  assert.match(message, /requests · 2/);
  assert.match(message, /this range · 1/);
  assert.match(message, /Recent model snapshots only · 2/);
  assert.match(message, /point limits · 2/);
  assert.match(message, /Fallback history · 1/);
  assert.match(message, /Bucket averages · 1/);

  const fresh = summarizeFreshness({
    fresh: 11, stale: 0, delayed: 0, noData: 0, bad: 0, unresolved: 0, unknown: 0, contactLost: false,
  });
  const html = render(<><DataFreshnessIndicator freshness={fresh} /><DashboardHistoryNotice message={message} /></>);
  assert.match(html, /Latest fresh/);
  assert.match(html, /11\/11/);
  assert.match(html, /History limited/);
  assert.match(html, /aria-haspopup="dialog"/);
  assert.doesNotMatch(html, /Data fresh<\/|History complete/);
  assert.equal(historyNotice([active, { ...active, data: null }]), '');
  assert.equal(render(<DashboardHistoryNotice message="" />), '');
});

test('long fidelity notes are accessible per series without widening the chart', () => {
  const list = ['Source Alpha', 'Source Beta'].flatMap((name) => historyNotes({
    ...snapshot, bucket_ms: null, points: [], notes: ['Limited coverage '.repeat(55)],
  }, name));
  const html = render(<Footnote theme={BUILTIN_TOKENS.factorix_light} items={list} height={FOOTNOTE_H} />);
  assert.match(html, /Source Alpha: recent model snapshots only/);
  assert.match(html, /Source Beta: recent model snapshots only/);
  assert.match(html, /aria-label="Chart notes · 4 notes"/);
  assert.match(html, /aria-haspopup="dialog"/);
  assert.match(html, /class="truncate"/);
  assert.equal(operatorNote('Recorded in db.table (col) according to its recording policy.'), 'recorded according to policy');
  assert.equal(operatorNote('Pressure low'), 'Pressure low');
});

test('history details and individual chart notes have independent native keyboard targets', () => {
  const messages = historyNotice([{ ...active, data: snapshot }]);
  const names = ['Flow', 'Pressure', 'Speed', 'Power'];
  const html = render(<>
    <DashboardHistoryNotice message={messages} />
    {names.map(name => <Footnote key={name} theme={BUILTIN_TOKENS.factorix_light}
      items={historyNotes({ ...snapshot, bucket_ms: null, points: [], notes: [] }, name)} height={FOOTNOTE_H} />)}
  </>);
  const targets = html.match(/<button [^>]*aria-haspopup="dialog"[^>]*>/g) || [];
  assert.equal(targets.length, 5);
  for (const target of targets) {
    assert.match(target, /type="button"/);
    assert.doesNotMatch(target, /tabindex="-1"|disabled/i);
  }
  assert.match(targets[0], /History details/);
  names.forEach((name, i) => assert.ok(targets[i + 1].includes('aria-description="' + name + ': recent model snapshots only"')));
});
