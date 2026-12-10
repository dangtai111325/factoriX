#!/usr/bin/env node
/**
 * harness/toolchain/selftest.mjs — behavioural test for harness/extract/ts_index.mjs.
 *
 * Runs inside the offline sandbox (no network, read-only checkout) over the fixtures in
 * harness/toolchain/selftest/fixtures and asserts the documented contract: shapes, symbol lines,
 * resolved vs unresolved imports, JSX routes, parse errors, path normalisation and determinism.
 * Exit code 1 on any failed assertion.
 */

import { execFileSync } from 'node:child_process';

const ROOT = '/repo';
const SCRIPT = '/repo/harness/extract/ts_index.mjs';
const FIX = 'harness/toolchain/selftest/fixtures';

const failures = [];
function check(label, condition, detail) {
  if (!condition) failures.push(detail ? `${label}: ${detail}` : label);
}

function run(request) {
  return execFileSync(process.execPath, [SCRIPT], {
    input: JSON.stringify(request),
    maxBuffer: 64 * 1024 * 1024,
    encoding: 'utf8',
  });
}

function byPath(doc, path) {
  return doc.files.find((file) => file.path === path);
}

function hasSymbol(file, expected) {
  return file.symbols.some(
    (symbol) =>
      symbol.name === expected.name &&
      symbol.kind === expected.kind &&
      symbol.line === expected.line &&
      symbol.end === expected.end,
  );
}

const ORDER = [`${FIX}/a.ts`, `${FIX}/b.ts`, `${FIX}/c.tsx`, `${FIX}/widget.tsx`, `${FIX}/broken.ts`];
const first = run({ root: ROOT, paths: ORDER });
const second = run({ root: ROOT, paths: ORDER });

check('deterministic output', first === second);
check('output is a single JSON document', first.trim().endsWith('}') && first.trim().startsWith('{'));

const doc = JSON.parse(first);
check('files array', Array.isArray(doc.files));
check('input order preserved', doc.files.length === ORDER.length && doc.files.every((file, i) => file.path === ORDER[i]),
  doc.files.map((file) => file.path).join(','));

const a = byPath(doc, `${FIX}/a.ts`);
const b = byPath(doc, `${FIX}/b.ts`);
const c = byPath(doc, `${FIX}/c.tsx`);
const widget = byPath(doc, `${FIX}/widget.tsx`);
const broken = byPath(doc, `${FIX}/broken.ts`);

for (const file of doc.files) {
  check(`contract keys ${file.path}`, Object.keys(file).sort().join(',') === 'errors,path,refs,routes,symbols');
}

// ---- symbols -------------------------------------------------------------------------------
check('a.ts symbols', hasSymbol(a, { name: 'Alpha', kind: 'class', line: 5, end: 9 }));
check('a.ts method', hasSymbol(a, { name: 'Alpha.run', kind: 'method', line: 6, end: 8 }));
check('a.ts function', hasSymbol(a, { name: 'outer', kind: 'function', line: 11, end: 14 }));
check('a.ts nested function', hasSymbol(a, { name: 'outer.inner', kind: 'function', line: 12, end: 12 }));
check('a.ts arrow const', hasSymbol(a, { name: 'fetchAll', kind: 'function', line: 16, end: 18 }));
check('a.ts arrow require', hasSymbol(a, { name: 'missingModule', kind: 'function', line: 20, end: 20 }));

check('b.ts interface', hasSymbol(b, { name: 'Shape', kind: 'interface', line: 1, end: 4 }));
check('b.ts interface property', hasSymbol(b, { name: 'Shape.kind', kind: 'property', line: 2, end: 2 }));
check('b.ts interface method', hasSymbol(b, { name: 'Shape.area', kind: 'method', line: 3, end: 3 }));
check('b.ts function', hasSymbol(b, { name: 'beta', kind: 'function', line: 6, end: 8 }));
check('b.ts enum', hasSymbol(b, { name: 'Level', kind: 'enum', line: 10, end: 13 }));
check('b.ts type alias', hasSymbol(b, { name: 'Alias', kind: 'type', line: 15, end: 15 }));
check('widget.tsx symbol', hasSymbol(widget, { name: 'Widget', kind: 'function', line: 1, end: 3 }));

for (const file of doc.files) {
  for (const symbol of file.symbols) {
    check(`symbol shape ${file.path}:${symbol.name}`,
      typeof symbol.name === 'string' && symbol.name !== '' &&
      typeof symbol.kind === 'string' && Number.isInteger(symbol.line) && Number.isInteger(symbol.end) &&
      symbol.line >= 1 && symbol.end >= symbol.line);
  }
}

// ---- refs: resolved vs unresolved ----------------------------------------------------------
const importRefs = (file) => file.refs.filter((ref) => ref.kind === 'import');
const callRefs = (file) => file.refs.filter((ref) => ref.kind === 'call');
const findRef = (file, kind, name, line) =>
  file.refs.find((ref) => ref.kind === kind && ref.name === name && (line === undefined || ref.line === line));

const bTarget = `${FIX}/b.ts`;
const importB = findRef(a, 'import', './b', 1);
check('a.ts relative import resolved', importB && importB.target_path === bTarget, JSON.stringify(importB));
check('a.ts type import resolved', (findRef(a, 'import', './b', 2) || {}).target_path === bTarget);
check('bare import stays unresolved', findRef(a, 'import', 'react', 3) && !('target_path' in findRef(a, 'import', 'react', 3)));
check('missing module stays unresolved', findRef(a, 'import', './nope', 20) && !('target_path' in findRef(a, 'import', './nope', 20)));

const callBeta = findRef(a, 'call', 'beta', 7);
check('call to imported symbol carries target', callBeta && callBeta.target_path === bTarget, JSON.stringify(callBeta));
const callInner = findRef(a, 'call', 'inner', 13);
check('local call has no invented target', callInner && !('target_path' in callInner), JSON.stringify(callInner));
const callUnknown = findRef(a, 'call', 'alphaThing', 17);
check('unknown call has no target', callUnknown && !('target_path' in callUnknown));

check('js extension substituted', (findRef(c, 'import', './b.js', 3) || {}).target_path === bTarget);
check('tsx target resolved', (findRef(c, 'import', './widget', 2) || {}).target_path === `${FIX}/widget.tsx`);

for (const file of doc.files) {
  for (const ref of file.refs) {
    check(`ref kind ${file.path}`, ref.kind === 'import' || ref.kind === 'call');
    check(`ref line ${file.path}:${ref.name}`, Number.isInteger(ref.line) && ref.line >= 1);
    if ('target_path' in ref) {
      check(`target normalised ${file.path}:${ref.name}`,
        ref.target_path === undefined ||
        (typeof ref.target_path === 'string' && !ref.target_path.startsWith('/') && !ref.target_path.includes('..')));
    }
  }
}
check('no lowercase jsx tag refs', !c.refs.some((ref) => ref.name === 'div'));

// ---- routes --------------------------------------------------------------------------------
const routes = c.routes.filter((route) => route.path === '/alpha' || route.path === '/beta');
check('two jsx routes', routes.length === 2, JSON.stringify(c.routes));
check('route component name', routes.some((route) => route.path === '/alpha' && route.name === 'Widget'));
check('route line', routes.some((route) => route.path === '/alpha' && route.line === 8));
check('route native element name', routes.some((route) => route.path === '/beta' && route.name === 'div'));
for (const route of c.routes) {
  check('route method is null (no HTTP method in a client route)', route.method === null);
  check('route path is absolute', typeof route.path === 'string' && route.path.startsWith('/'));
}

// ---- errors --------------------------------------------------------------------------------
check('clean file has no errors', a.errors.length === 0, JSON.stringify(a.errors));
check('syntax error reported', broken.errors.length > 0 && /^TS\d+:/.test(broken.errors[0]), JSON.stringify(broken.errors));

// ---- path handling -------------------------------------------------------------------------
const normalised = JSON.parse(run({ root: ROOT, paths: [`${FIX}/../fixtures/a.ts`, `${ROOT}/${FIX}/b.ts`] }));
check('dot-segments normalised', normalised.files[0].path === `${FIX}/a.ts`, normalised.files[0].path);
check('absolute path accepted under root', normalised.files[1].path === `${FIX}/b.ts`, normalised.files[1].path);

const escaped = JSON.parse(run({ root: ROOT, paths: ['../outside.ts'] }));
check('escaping path refused', escaped.files.length === 1 && escaped.files[0].errors[0].startsWith('path-outside-root'),
  JSON.stringify(escaped.files[0].errors));

const duplicate = JSON.parse(run({ root: ROOT, paths: [ORDER[0], ORDER[0]] }));
check('duplicate paths collapsed', duplicate.files.length === 1);

const unsupported = JSON.parse(run({ root: ROOT, paths: ['README.md'] }));
check('unsupported extension reported', unsupported.files[0].errors[0] === 'unsupported-extension: .md',
  JSON.stringify(unsupported.files[0].errors));

check('no absolute paths leaked', !first.includes(ROOT + '/') && !first.includes(ROOT + '"'));

// ---- summary -------------------------------------------------------------------------------
const totals = doc.files.reduce(
  (acc, file) => ({
    symbols: acc.symbols + file.symbols.length,
    refs: acc.refs + file.refs.length,
    resolved: acc.resolved + file.refs.filter((ref) => 'target_path' in ref).length,
    routes: acc.routes + file.routes.length,
    errors: acc.errors + file.errors.length,
  }),
  { symbols: 0, refs: 0, resolved: 0, routes: 0, errors: 0 },
);

process.stdout.write(
  `selftest: files=${doc.files.length} symbols=${totals.symbols} refs=${totals.refs}` +
    ` resolved=${totals.resolved} routes=${totals.routes} errors=${totals.errors} bytes=${first.length}\n`,
);

if (failures.length > 0) {
  process.stderr.write(`selftest: ${failures.length} failed assertion(s)\n`);
  for (const failure of failures) process.stderr.write(`  - ${failure}\n`);
  process.exit(1);
}
process.stdout.write('selftest: all assertions passed\n');
