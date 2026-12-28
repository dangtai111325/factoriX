import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { inspectOutput, outputSchema } from '../src/pages/13_DataModels/previewOutput';
import { fieldMessages } from '../src/pages/13_DataModels/spec';
import { indexCatalog } from '../src/pages/13_DataModels/rules';
import type { ApiSpec, CatalogSignal, PreviewField } from '../src/pages/13_DataModels/types';
import { PreviewFields, needsReview } from '../src/pages/13_DataModels/wizard/PreviewFields';
import { PreviewPane } from '../src/pages/13_DataModels/wizard/PreviewPane';

const spec: ApiSpec = {
  version: 2,
  root: { type: 'object', children: [
    { type: 'array', key: 'rack/~a', children: [
      { type: 'field', mode: 'mapping', value_type: 'int', ref: { signal_id: 'private-signal' } },
      { type: 'field', mode: 'calculated', value_type: 'bool', expr: 'private-rule()' },
      { type: 'field', mode: 'calculated', value_type: 'float', round_digits: 0 },
    ] },
    { type: 'field', key: 'at', mode: 'calculated', value_type: 'timestamp' },
    { type: 'field', key: '__proto__', mode: 'calculated', value_type: 'auto' },
    { type: 'field', key: 'doc', mode: 'calculated', value_type: 'json' },
    { type: 'array', key: 'empty', children: [] },
  ] },
};
const body = '{"rack/~a":[9007199254740993,false,0.0],"at":null,"__proto__":1,"doc":{"alarm":1},"empty":[]}';
const fields: PreviewField[] = [
  { path: '/rack~1~0a/0', value: JSON.parse(body)['rack/~a'][0], quality: 'good', error: null },
  { path: '/rack~1~0a/1', value: false, quality: 'good', error: null },
  { path: '/rack~1~0a/2', value: 0, quality: 'good', error: null },
  { path: '/at', value: null, quality: 'good', error: 'Timestamp out of range.' },
  { path: '/__proto__', value: 1, quality: 'good', error: null },
  { path: '/doc', value: { alarm: 1 }, quality: 'good', error: null },
];

test('draft schema describes exact tuple positions and nullable leaves without copying input identities', () => {
  const text = outputSchema(spec)!;
  assert.doesNotMatch(text, /private-|signal_id|expr/);
  const schema = JSON.parse(text);
  assert.equal(schema.$schema, 'https://json-schema.org/draft/2020-12/schema');
  assert.deepEqual(schema.required, ['rack/~a', 'at', '__proto__', 'doc', 'empty']);
  assert.equal(schema.additionalProperties, false);
  assert.deepEqual(schema.properties['rack/~a'], {
    type: 'array', minItems: 3, maxItems: 3,
    prefixItems: [{ type: ['integer', 'null'] }, { type: ['boolean', 'null'] }, { type: ['number', 'null'] }],
    items: false,
  });
  assert.deepEqual(schema.properties.at, { type: ['string', 'null'], format: 'date-time' });
  assert.deepEqual(schema.properties.doc, {});
  assert.ok(Object.hasOwn(schema.properties, '__proto__'));
  assert.deepEqual(schema.properties.__proto__, {});
  assert.equal(schema.properties.empty.maxItems, 0);
  assert.equal(schema.properties.empty.prefixItems, undefined);
});

test('strict, empty and duplicate drafts cannot publish an inaccurate schema', () => {
  assert.equal(outputSchema({ ...spec, strict: {} as ApiSpec['strict'] }), null);
  assert.equal(outputSchema({ version: 2, root: { type: 'object', children: [] } }), null);
  const repeated = spec.root.children[0];
  assert.equal(outputSchema({ version: 2, root: { type: 'object', children: [repeated, repeated] } }), null);
});

test('ordered carrier restores exact large counters and decimal literals in nested array fields', () => {
  const output = inspectOutput(spec, body, fields);
  assert.equal(String(fields[0].value), '9007199254740992');
  assert.equal(output[0].literal, '9007199254740993');
  assert.ok(output[0].wideInteger);
  assert.equal(output[0].signalId, 'private-signal');
  assert.equal(output[1].literal, 'false');
  assert.equal(output[2].literal, '0.0');
  assert.equal(output[2].roundDigits, 0);
  assert.deepEqual(output.map(f => f.observed), ['integer', 'boolean', 'number', 'null', 'integer', 'object']);
  assert.deepEqual(output.filter(needsReview).map(f => f.path), ['/at']);
  const index = indexCatalog({
    resources: [{ id: 'mix', name: 'Mixer', code: 'DV-407', parentId: null, type: 'machine' }],
    signals: [{ id: 'private-signal', resourceId: 'mix', name: 'Power', key: 'power', unit: 'kW', dataType: 'float64' } as CatalogSignal],
    typeNames: {},
  });
  const html = renderToStaticMarkup(<PreviewFields fields={output} index={index} onJump={() => {}} />);
  for (const label of ['9007199254740993', 'lossless parser', 'Input float64 kW', 'JSON integer', 'Round 0',
    'Timestamp out of range.', 'Search output fields']) assert.ok(html.includes(label), label);
  assert.doesNotMatch(html, /9007199254740992|private-signal/);
});

test('a type mismatch or missing path with good input quality disables sample copying', () => {
  const malformed = '{"rack/~a":["3"]}';
  const output = inspectOutput(spec, malformed, fields.slice(0, 2));
  assert.match(output[0].typeIssue!, /Expected integer, received string/);
  assert.match(output[1].typeIssue!, /Missing from the output/);
  assert.equal(output.filter(needsReview).length, 2);
  const html = renderToStaticMarkup(<PreviewPane
    result={{ fields: output, quality: null, body: malformed, sampledAt: null, errors: [] }}
    error={null} running={false} unsupported={false} paused={false} onPause={() => {}} onRefresh={() => {}}
    sampleMs={1000} errors={[]} onJump={() => {}} emptyBody={false} schema={outputSchema(spec)} />);
  assert.match(html, /disabled=""[^>]*>.*?Copy JSON/);
  assert.match(html, />Schema</);
  assert.doesNotMatch(html, /Input quality good/);
});

test('null remains an allowed output and uncertain copies are clearly marked as samples', () => {
  const sample = '{"at":null}';
  const output = inspectOutput(spec, sample, [{ path: '/at', value: null, error: null, quality: 'stale' }]);
  assert.equal(output[0].typeIssue, null);
  assert.equal(needsReview(output[0]), true);
  const html = renderToStaticMarkup(<PreviewPane
    result={{ fields: output, quality: null, body: sample, sampledAt: null, errors: [] }}
    error={null} running={false} unsupported={false} paused={false} onPause={() => {}} onRefresh={() => {}}
    sampleMs={1000} errors={[]} onJump={() => {}} emptyBody={false} />);
  assert.match(html, /Copy sample/);
  assert.match(html, /missing or unreliable/);
});

test('field diagnostics explain how to fix the input once before preview errors and warnings', () => {
  const rows = [
    { path: '/value', message: 'Check units', severity: 'warning' as const },
    { path: '/value', message: 'Choose a signal' },
    { path: '/value', message: 'Missing reference' },
  ];
  assert.deepEqual(fieldMessages(rows, 'Missing reference'), ['Choose a signal', 'Missing reference', 'Check units']);
  assert.deepEqual(fieldMessages(rows.slice(0, 1), 'Timeout'), ['Timeout', 'Check units']);
  assert.deepEqual(fieldMessages([], null), []);
});
