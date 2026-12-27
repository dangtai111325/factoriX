import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server.browser';

import { PROTOCOL_LABEL } from '../src/lib/protocols';
import { fieldEditorId } from '../src/pages/06_AddDataWizard/collectionStart';
import { FieldTable } from '../src/pages/06_AddDataWizard/FieldTable';
import { emptyRow } from '../src/pages/06_AddDataWizard/wizardModel';
import type { ProtocolType } from '../src/types';

test('each mapping row exposes a single keyboard target for every Review shortcut, including structured addresses', () => {
  for (const protocol of Object.keys(PROTOCOL_LABEL) as ProtocolType[]) {
    const rows = ['inlet', 'outlet'].map(key => emptyRow(protocol, { key, id: 'draft-' + key }));
    const html = renderToStaticMarkup(<FieldTable protocol={protocol} rows={rows} onChange={() => {}} onConfigureAddress={() => {}} />);
    const targets = [...html.matchAll(/<(?:button|input|select)\b[^>]*\bid="([^"]+)"/g)].map(match => match[1]);
    for (const row of rows) {
      for (const cell of ['key', 'unit', 'type', 'address'] as const) {
        const expected = fieldEditorId(row.id, cell);
        assert.equal(targets.filter(id => id === expected).length, 1, protocol + ' ' + expected);
      }
    }
  }
});
