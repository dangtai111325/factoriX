import { api, ApiError } from '../api/client';

type TraceInfo = { id: string; signal_ids: string[]; started_at_ms: number; expires_at_ms: number; hard_end_ms: number; stopped: boolean };
type TraceRow = { stage: 'T6' | 'T7'; event: string; us: number; visible: boolean };
const STORAGE = 'fx.browser-trace.v1';
const MAX_PENDING = 2048;
let session: TraceInfo | null = null;
let restored = false;
let pending: { batch_id: string; rows: TraceRow[]; dropped: number } | null = null;
let rows: TraceRow[] = [];
let dropped = 0;
let timer: number | null = null;
let busy = false;
let lastRenew = 0;
const frames = new Set<string>();
const rendered = new Set<string>();
const base = '/api/v1/system/browser-trace';
const nowUs = () => Math.round((performance.timeOrigin + performance.now()) * 1000);
function write(path: string, body: object) {
  return api(path, { method: 'POST', body: JSON.stringify(body), cache: 'no-store' });
}
function store() {
  try {
    if (session) sessionStorage.setItem(STORAGE, JSON.stringify(session));
    else sessionStorage.removeItem(STORAGE);
  } catch { /* Storage is optional. */ }
}
function clear() {
  session = null; rows = []; dropped = 0; pending = null; frames.clear(); rendered.clear(); store();
  if (timer !== null) window.clearInterval(timer);
  timer = null;
}
function arm() {
  if (timer === null && typeof window !== 'undefined') timer = window.setInterval(() => void flush(), 1000);
}
function restore() {
  if (restored || typeof window === 'undefined') return;
  restored = true;
  try {
    const raw = sessionStorage.getItem(STORAGE);
    if (!raw) return;
    const parsed = JSON.parse(raw) as TraceInfo;
    if (parsed.id && Array.isArray(parsed.signal_ids) && parsed.expires_at_ms > Date.now() && !parsed.stopped) {
      session = parsed; lastRenew = Date.now(); arm();
    } else sessionStorage.removeItem(STORAGE);
  } catch { /* Invalid or unavailable storage. */ }
}
export function browserTraceSession() { restore(); return session; }
export async function startBrowserTrace(ids: string[]) {
  if (browserTraceSession()) throw new Error('Stop the current capture first.');
  const info = await write(base, { signal_ids: ids }) as TraceInfo;
  session = info; lastRenew = Date.now(); store(); arm();
  return info;
}
function enqueue(stage: TraceRow['stage'], event: string, us: number, visible = document.visibilityState === 'visible') {
  if (rows.length >= MAX_PENDING) { dropped++; return; }
  rows.push({ stage, event, us, visible });
}
function remember(set: Set<string>, event: string) {
  if (set.size >= 4096) set.delete(set.values().next().value as string);
  set.add(event);
}
export function traceFrame(signal: string, event: unknown, us: number) {
  if (typeof event !== 'string' || !/^[0-9a-f]{24}$/.test(event)) return;
  restore();
  if (!session || session.expires_at_ms <= Date.now() || !session.signal_ids.includes(signal) || frames.has(event)) return;
  remember(frames, event); enqueue('T6', event, us);
}
export function traceDom(event: string | undefined, visible: boolean) {
  if (!event || !session || !frames.has(event) || rendered.has(event) || session.expires_at_ms <= Date.now()) return;
  remember(rendered, event); enqueue('T7', event, nowUs(), visible);
}
export const browserFrameTime = () => { restore(); return session ? nowUs() : 0; };
function randomId() {
  const b = new Uint8Array(16); crypto.getRandomValues(b);
  b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
  const h = Array.from(b, n => n.toString(16).padStart(2, '0')).join('');
  return h.slice(0, 8) + '-' + h.slice(8, 12) + '-' + h.slice(12, 16) + '-' + h.slice(16, 20) + '-' + h.slice(20);
}
async function flush() {
  if (busy || !session) return false;
  const current = session;
  if (Date.now() >= current.expires_at_ms) { clear(); return false; }
  busy = true;
  try {
    if (Date.now() - lastRenew >= 120000) {
      session = await write(base + '/' + current.id + '/renew', {}) as TraceInfo;
      lastRenew = Date.now(); store();
    }
    for (let n = 0; n < 4 && (rows.length || dropped); n++) {
      if (!pending) pending = { batch_id: randomId(), rows: rows.slice(0, 64), dropped };
      const batch = pending;
      await write(base + '/' + current.id + '/rows', batch);
      rows.splice(0, batch.rows.length); dropped -= batch.dropped; pending = null;
    }
    return true;
  } catch (err) {
    if (err instanceof ApiError && [401, 403, 404, 409].includes(err.status)) clear();
    // A transient failure retains only the bounded metadata buffer.
    return false;
  } finally { busy = false; }
}
export async function stopBrowserTrace() {
  const current = browserTraceSession();
  if (!current) return;
  while (busy) await new Promise(resolve => window.setTimeout(resolve, 50));
  for (let i = 0; i < 33 && (rows.length || dropped || pending); i++) {
    if (!await flush()) throw new Error('Trace metadata could not be uploaded. Retry before stopping.');
  }
  if (!session) return;
  await write(base + '/' + current.id + '/stop', {});
  clear();
}
export async function exportBrowserTrace(id: string) {
  let after = 0; const items: unknown[] = []; let lost = 0; let clientDropped = 0;
  do {
    const page = await api<{ items: unknown[]; next_after: number; has_more: boolean; lost_before: number; client_dropped: number }>(
      base + '/' + encodeURIComponent(id) + '?after=' + after + '&limit=1000', { cache: 'no-store' });
    items.push(...page.items); lost = Math.max(lost, page.lost_before); clientDropped = page.client_dropped;
    if (!page.has_more || page.next_after <= after) break;
    after = page.next_after;
  } while (items.length < 50000);
  const blob = new Blob([JSON.stringify({ schema: 'factorix.browser-trace.v1', lost_before: lost, client_dropped: clientDropped, items })],
    { type: 'application/json' });
  const url = URL.createObjectURL(blob); const link = document.createElement('a');
  link.href = url; link.download = 'browser-trace-' + id + '.json'; link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
