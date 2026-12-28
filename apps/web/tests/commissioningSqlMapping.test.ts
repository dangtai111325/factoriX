import test from 'node:test'
import assert from 'node:assert/strict'
import { sqlMappingVerified } from '../src/lib/commissioning'

test('SQL preview alone cannot approve a mapping, edited mapping or changed timestamp', () => {
  const preview = { status: 'PASSED', passed: true, stages: [{ stage: 'PREVIEW', status: 'PASSED' }], samples: {} }
  const mapping = { ...preview, stages: [{ stage: 'MAP', status: 'PASSED' }] }
  const key = JSON.stringify(['query A', 'timestamp', ['speed', 'uint16', false]])
  assert.equal(sqlMappingVerified(preview, key, key), false)
  assert.equal(sqlMappingVerified(mapping, key, key), true)
  for (const change of ['query A', 'timestamp', 'speed', 'uint16', 'false']) {
    assert.equal(sqlMappingVerified(mapping, key, key.replace(change, 'changed')), false)
  }
  assert.equal(sqlMappingVerified({ ...mapping, passed: false }, key, key), false)
  assert.equal(sqlMappingVerified(mapping, null, key), false)
})
