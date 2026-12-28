import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import assert from 'node:assert/strict';
import test from 'node:test';
import { LazyTrendDialog } from '../src/features/dashboard/components/LazyTrendDialog';

test('A closed trend allocates no chart, subscriptions or runtime context', () => {
  assert.equal(renderToStaticMarkup(<LazyTrendDialog open={false} series={[]} onClose={() => {}} />), '');
});

test('Viewer and Studio reach ECharts only through dynamic imports', async () => {
  const esbuild: typeof import('esbuild') = createRequire(resolve('package.json'))('esbuild');
  const viewer = 'src/pages/15_Dashboards/DashboardViewPage.tsx';
  const studio = 'src/pages/15_Dashboards/studio/DashboardStudioPage.tsx';
  const root = 'src/features/dashboard/';
  const chart = root + 'widgets/EChart.tsx';
  const { metafile } = await esbuild.build({
    entryPoints: [viewer, studio],
    bundle: true,
    write: false,
    packages: 'external',
    outdir: 'out',
    format: 'esm',
    metafile: true,
    logLevel: 'silent',
    loader: { '.css': 'empty', '.png': 'file', '.svg': 'file' },
  });
  function eager(entry: string) {
    const paths = new Set<string>();
    const walk = (file: string) => {
      if (paths.has(file)) return;
      paths.add(file);
      for (const dependency of metafile.inputs[file]?.imports || []) {
        if (dependency.kind !== 'dynamic-import') walk(dependency.path);
      }
    };
    walk(entry);
    return paths;
  }
  for (const route of [viewer, studio]) {
    const files = eager(route);
    assert.ok(files.has(root + 'widgets/KpiWidget.tsx'));
    assert.ok(files.has(root + 'widgets/ex/R1TableAndCompareWidgets.tsx'));
    assert.ok(!files.has(chart));
    assert.ok(!files.has('echarts/core'));
    assert.ok(!files.has(root + 'components/PopupTrendDialog.tsx'));
  }
  for (const entry of ['components/PopupTrendDialog.tsx', 'widgets/TimeseriesWidget.tsx', 'widgets/ex/R1ChartWidgets.tsx']) {
    assert.ok(eager(root + entry).has(chart), entry);
  }
});
