import test from 'node:test';
import assert from 'node:assert/strict';
import { childPath, evaluateNode, fromValue, validMappingPath } from '../src/pages/06_AddDataWizard/jsonTree';
import { validateRows, type FieldRow } from '../src/pages/06_AddDataWizard/wizardModel';

test('reject partial mappings before the wizard contacts the source', () => {
  const row: FieldRow = {
    id: 'one', key: 'signal', dataType: 'float64', displayName: 'Signal', unit: '',
    nullable: false, roundDigits: '', topic: 'zone/machine', path: '/values',
  };
  for (const protocol of ['mqtt', 'http', 'websocket'] as const) {
    for (const jsonpath of ['', '$.', '$.part.', '$..x', '$.missing[', '$[*][*]', '$.a-b', '$.' + 'x'.repeat(511)]) {
      const result = validateRows([{ ...row, jsonpath }], protocol, new Set());
      assert.equal(result.hasError, true, jsonpath);
      assert.match(result.rows[0].error!, /JSONPath/);
    }
  }
});

test('retain collector paths with indexes, Unicode names, quoted keys and one wildcard', () => {
  for (const path of ['$', '$.áp_suất', '$["a.b"]', "$['a-b']", '$.items[*].value', '$.[-1]', '$.rows[ 1 ]']) {
    assert.equal(validMappingPath(path), true, path);
  }
  const value = fromValue({ '$key': [1, 2] });
  assert.equal(childPath('$', '$key'), '$["$key"]');
  assert.deepEqual(evaluateNode(value, '$["$key"][-1]'), fromValue(2));
});
