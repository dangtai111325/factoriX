import assert from 'node:assert/strict'
import test from 'node:test'
import { loginDestination } from '../src/features/auth/loginDestination'

test('sign-in restores the original route including filters and fragment', () => {
  for (const path of ['/edge/sync', '/dashboards/plant?range=1h#panel-2']) {
    assert.equal(loginDestination(path), path)
  }
})

test('invalid, cross-origin and guest destinations fall back to Overview', () => {
  for (const from of [null, {}, '', 'https://example.org', '//example.org', '/\\example.org',
    '/\n/example.org', '/login?tab=1', '/setup', '/a/%2e./login', '/register/', '/reset-password']) {
    assert.equal(loginDestination(from), '/overview')
  }
})
