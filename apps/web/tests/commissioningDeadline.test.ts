import test from 'node:test'
import assert from 'node:assert/strict'
import { commissioningPollBudget } from '../src/lib/commissioning'

test('server timeout covers long captures with one polling margin even when the browser clock is wrong', () => {
  for (const seconds of [30, 45, 50, 80]) {
    assert.equal(commissioningPollBudget({ timeout_seconds: seconds, deadline_at: '2000-01-01T00:00:00Z' }, 45000), seconds * 1000 + 5000)
  }
  assert.equal(commissioningPollBudget({}, 45000), 45000)
})
