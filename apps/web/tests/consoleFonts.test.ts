import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (path: string) => readFileSync(path, 'utf8');

test('appliances ship the console fonts with Vietnamese glyphs and their notices', () => {
  assert.doesNotMatch(read('index.html'), /fonts\.(googleapis|gstatic)\.com/);
  for (const [id, family] of [['inter', 'Inter Variable'], ['jetbrains-mono', 'JetBrains Mono Variable']]) {
    const pkg = '@fontsource-variable/' + id;
    assert.ok(read('src/main.tsx').includes("import '" + pkg + "'"));
    const css = read('node_modules/' + pkg + '/index.css');
    assert.ok(css.includes("font-family: '" + family + "'"));
    assert.ok(css.includes(id + '-vietnamese-wght-normal.woff2'));
    assert.ok(read('src/index.css').includes("'" + family + "'"));
    const normalize = (value: string) => value.replace(/\s+/g, ' ').trim();
    assert.equal(normalize(read('public/licenses/' + id + '-OFL.txt')), normalize(read('node_modules/' + pkg + '/LICENSE')));
  }
});
