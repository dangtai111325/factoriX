import test from 'node:test'
import assert from 'node:assert/strict'
import { extractCapture } from '../src/lib/commissioning'

test('summary-only rows retain topic evidence but are marked as unusable for mapping', () => {
  const result = extractCapture({
    truncated: true, omitted_groups: 2, omitted_messages: 5, raw_omitted_groups: 1,
    samples: [
      { topic: 'plant/one', count: 9, truncated: true, payload: { preview: 'partial' } },
      { topic: 'plant/two', count: 1, truncated: false, payload: { speed: 2 } },
    ],
  })
  assert.deepEqual(result.samples.map((s) => s.topic), ['plant/one', 'plant/two'])
  assert.deepEqual(result.samples.filter((s) => !s.truncated).map((s) => s.payload), [{ speed: 2 }])
  assert.match(result.captureWarning!, /plant\/one/)
  assert.match(result.captureWarning!, /2 group.*5 message/)
  assert.match(result.captureWarning!, /Original text omitted for 1/)
})

test('distinguish a legacy oversized result from an empty capture and a normal raw sample', () => {
  assert.match(extractCapture({ truncated: true }).captureWarning!, /size limit/)
  assert.match(extractCapture([{ topic: 'abc', truncated: true }]).captureWarning!, /Summary/)
  assert.equal(extractCapture({ samples: [] }).captureWarning, undefined)
  const raw = '{"t":0.0000}'
  const result = extractCapture({ samples: [{ topic: 't', raw, payload: { t: 0 } }] })
  assert.equal(result.captureWarning, undefined)
  assert.equal(result.samples[0].raw, raw)
})
