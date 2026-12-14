// Transport for the console's JSON API.
//
// Two rules are enforced here rather than at each call site:
//   * every non-GET carries the double-submit CSRF header, read from the readable cookie the
//     console sets, because the server refuses a mutation whose header and cookie disagree;
//   * a 401 means the window lost its authorization, so the shell is told once, here.

const CSRF_HEADER = 'X-CSRF-Token';
const DEFAULT_CSRF_COOKIE = 'fx_setup_csrf';

let csrfCookie = DEFAULT_CSRF_COOKIE;
let onUnauthorized = () => {};

export function configure({ csrfCookieName, unauthorized } = {}) {
  if (csrfCookieName) csrfCookie = csrfCookieName;
  if (typeof unauthorized === 'function') onUnauthorized = unauthorized;
}

function readCookie(name) {
  if (!document.cookie) return '';
  for (const part of document.cookie.split(';')) {
    const trimmed = part.trim();
    const split = trimmed.indexOf('=');
    if (split === -1) continue;
    if (trimmed.slice(0, split) === name) return trimmed.slice(split + 1);
  }
  return '';
}

async function request(method, path, body) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method !== 'GET') headers[CSRF_HEADER] = readCookie(csrfCookie);

  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      credentials: 'same-origin',
      cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    const failure = new Error('The console on this machine did not answer.');
    failure.code = 'console_unreachable';
    throw failure;
  }

  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const detail = payload && payload.error ? payload.error : {};
    const failure = new Error(
      detail.message || `The console refused the request (HTTP ${response.status}).`,
    );
    failure.code = detail.code || 'request_failed';
    failure.statusCode = response.status;
    if (response.status === 401) onUnauthorized(failure);
    throw failure;
  }

  return payload ?? {};
}

export const get = (path) => request('GET', path);
export const post = (path, body = {}) => request('POST', path, body);

export const session = () => get('/api/session');
export const handoff = (code) => post('/api/session/handoff', { code });
export const logout = () => post('/api/session/logout', {});

export const action = (name, body = {}) =>
  post(`/api/actions/${encodeURIComponent(name)}`, body);

export const operation = (id) => get(`/api/operations/${encodeURIComponent(id)}`);

export const cancel = (id, body = {}) =>
  post(`/api/operations/${encodeURIComponent(id)}/cancel`, body);
