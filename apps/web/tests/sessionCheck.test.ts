import test from 'node:test'
import assert from 'node:assert/strict'
import { reportSessionRejection, watchSession } from '../src/lib/sessionCheck'

test('only a confirmed guest ends a session, even with concurrent rejected reads', async () => {
  let reads = 0
  let redirects = 0
  const stop = watchSession(async () => {
    reads++
    if (reads === 1) throw new Error('offline')
    if (reads === 2) return { user: { login: 'operator' } }
    if (reads === 3) return {}
    return { user: null }
  }, () => { redirects++ })
  try {
    reportSessionRejection(403, 'UNAUTHENTICATED')
    reportSessionRejection(401, 'MACHINE_UNAUTHORIZED')
    reportSessionRejection(401, 'INVALID_CREDENTIALS')
    assert.equal(reads, 0)
    for (let n = 1; n <= 4; n++) {
      reportSessionRejection(401, 'SESSION_EXPIRED')
      reportSessionRejection(401, 'UNAUTHENTICATED')
      await Promise.resolve()
      assert.equal(reads, n)
      assert.equal(redirects, n === 4 ? 1 : 0)
    }
  } finally {
    stop()
  }
})

test('a pending check cannot clear a later login after teardown', async () => {
  let expired = false
  const stop = watchSession(async () => ({ user: null }), () => { expired = true })
  reportSessionRejection(401, 'UNAUTHENTICATED')
  stop()
  await Promise.resolve()
  assert.equal(expired, false)
})
