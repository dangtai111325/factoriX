import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { DonutChart } from '../src/components/charts/DonutChart';

test('small quality segments remain visible without reporting perfect quality', () => {
  for (const [total, bad, goodLabel, badLabel] of [
    [450, 2, '99.56%', '0.44%'],
    [900, 2, '99.78%', '0.22%'],
    [100000, 1, '&gt;99.99%', '&lt;0.01%'],
  ] as const) {
    const html = renderToStaticMarkup(
      <DonutChart title="" total={total} segments={[
        { label: 'Good', value: total - bad, color: 'green' },
        { label: 'Bad', value: bad, color: 'red' },
      ]} />,
    );
    assert.ok(html.includes(`(${goodLabel})`));
    assert.ok(html.includes(`(${badLabel})`));
    assert.doesNotMatch(html, /<h4|stroke-linecap="round"/);
  }
});
