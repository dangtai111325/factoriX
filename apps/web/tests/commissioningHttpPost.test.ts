import test from 'node:test'
import assert from 'node:assert/strict'
import { httpReadMethod } from '../src/lib/commissioning'
import { type AddressSettings, buildAddress, describeAddress, emptyRow } from '../src/pages/06_AddDataWizard/wizardModel'

test('edit, new field, similar-resource display all preserve a stored HTTP POST method', () => {
  const base = { method: 'POST', body: '{"view":"latest"}' }
  const edited = { ...base, method: httpReadMethod(base.method) }
  assert.deepEqual(edited, base)
  const row = emptyRow('http', { path: '/status', jsonpath: '$.value' })
  const settings: AddressSettings = {
    protocol: 'http', mqttQos: 0, modbusUnitId: 1, timestampMode: 'none',
    timestampPath: '', opcTimestampNodeId: '', httpMethod: edited.method,
  }
  assert.equal(buildAddress(row, settings).method, 'POST')
  assert.match(describeAddress(row, 'http', settings.httpMethod), /^POST \/status/)
  assert.equal(httpReadMethod('post'), 'POST')
  assert.equal(httpReadMethod(undefined), 'GET')
  assert.equal(buildAddress(row, { ...settings, httpMethod: undefined }).method, 'GET')
})
