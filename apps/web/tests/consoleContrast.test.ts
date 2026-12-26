import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import tailwind from '../tailwind.config';

const css = readFileSync('src/index.css', 'utf8');
const colors = tailwind.theme.extend.colors;

function luminance(hex: string) {
  const component = (start: number) => {
    const c = parseInt(hex.slice(start, start + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * component(1) + 0.7152 * component(3) + 0.0722 * component(5);
}

test('normal text on operator surfaces has at least 4.5:1 contrast', () => {
  for (const name of ['fx-primary', 'fx-muted', 'fx-placeholder'] as const) {
    assert.equal(colors[name], 'var(--' + name + ')');
    const foreground = css.match(new RegExp('--' + name + ':\\s*(#[a-fA-F0-9]{6});'))?.[1];
    assert.ok(foreground, name);
    const surfaces = name === 'fx-placeholder' ? [colors['fx-surface']] : [
      colors['fx-surface'], colors['fx-bg-soft'], colors['fx-app-bg'],
      colors['fx-primary-tint'], '#F1F5F9', '#F8FAFC', '#FEF2F2',
    ];
    for (const background of surfaces) {
      const ratio = (luminance(background) + 0.05) / (luminance(foreground) + 0.05);
      assert.ok(ratio >= 4.5, name + ' on ' + background + ' measured ' + ratio);
    }
  }
});
