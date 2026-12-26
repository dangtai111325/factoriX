import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Braces, Check, Copy, Play } from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { serverNowMs } from '../../lib/serverClock';
import { listApplications, type Application } from './applicationsApi';
import { activeApplication, explorerBase, preview, type Point } from './explorerApi';
import { curlExample, safeExample } from './explorerExamples';
import { endpoints, publicBase, resolvePath, type Endpoint, type Schema } from './explorerModel';
import { PointBrowser } from './PointBrowser';
import { AssetBrowser } from './AssetBrowser';
import { HistoryEditor, historyDraft } from './HistoryEditor';
import { validateHistory, type HistoryMode } from './explorerHistory';

type Info = { version: string; role: string; capabilities: string[]; limits: Record<string, number> };
type Load = { info: Info; schema: Schema; apps: Application[] };
type Result = { payload: unknown; ms: number; status: number };

function message(error: unknown) {
  return error instanceof ApiError ? error.status + ' · ' + error.message : error instanceof Error ? error.message : 'Request failed.';
}

function Guide({ canSearch, canRead, canHistory, onBrowse }: { canSearch: boolean; canRead: boolean; canHistory: boolean; onBrowse: () => void }) {
  return (
    <Card title="Connection guide" subtitle="Data API v1">
      <ol className="list-decimal space-y-2 pl-5 text-[13px] text-[#334568]">
        <li>Choose an application with an active key. Its current grants determine the data returned here.</li>
        {canSearch && <li>Search data points by name or code. Check origin, asset, unit and point ID before selecting a source.</li>}
        {canRead && <li>Read the latest value and check quality, freshness, usable and age before using it.</li>}
        {canHistory && <li>For history, select a supported mode and a UTC window. Review coverage and gaps, then follow the cursor for each series.</li>}
        <li>For an external client, use the base URL and a separately issued application key stored in the client’s secret store. Send it as a Bearer credential.</li>
        <li>Follow the next cursor when listing points. Restart at the first page if the catalog or scope changes.</li>
      </ol>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        {canSearch && <Button variant="secondary" size="sm" onClick={onBrowse}>Browse points</Button>}
        <Link className="text-[13px] font-semibold text-[#D9141D] hover:underline" to="/integrations/applications">Manage applications</Link>
      </div>
      <p className="mt-3 text-[12px] text-[#657794]">Copied examples redact values and identifiers. Never paste credentials into a URL or example.</p>
    </Card>
  );
}

function HistoryResult({ payload }: { payload: unknown }) {
  if (!payload || typeof payload !== 'object' || !('series' in payload) || !Array.isArray(payload.series)) return null;
  const series = payload.series.filter((row): row is Record<string, unknown> => !!row && typeof row === 'object');
  const samples = series.reduce((total, row) => total + (Array.isArray(row.points) ? row.points.length : 0), 0);
  const more = series.some(row => typeof row.next_cursor === 'string' && row.next_cursor.length > 0);
  return <div className="space-y-2 p-3 text-[13px] text-[#334568]">
    <p>{series.length} series · {samples} returned samples</p>
    {series.map((row, index) => {
      const gaps = row.gaps && typeof row.gaps === 'object' ? row.gaps as Record<string, unknown> : {};
      const coverage = typeof gaps.coverage_pct === 'number' ? gaps.coverage_pct + '%' : 'unknown';
      const count = typeof gaps.gap_count === 'number' ? String(gaps.gap_count) : 'unknown';
      return <p key={index} className="break-all">{String(row.mode || 'Mode unknown')} · coverage {coverage} · gaps {count}</p>;
    })}
    {samples === 0 && <p>No samples returned for this window. Check the selected mode, retention and scope.</p>}
    {more && <p>More results are available. Reuse each series cursor with the same window, limit and application.</p>}
    <p className="text-[#657794]">Review reported coverage and gaps before using the result.</p>
  </div>;
}

export function ExplorerPage() {
  const [searchParams] = useSearchParams();
  const requestedEndpoint = searchParams.get('endpoint');
  const requestedId = searchParams.get('id');
  const [data, setData] = useState<Load | null>(null);
  const [loadError, setLoadError] = useState('');
  const [notice, setNotice] = useState('');
  const [reload, setReload] = useState(0);
  const [selected, setSelected] = useState('');
  const [appId, setAppId] = useState('');
  const [now, setNow] = useState(serverNowMs);
  const [scopeInfo, setScopeInfo] = useState<Info | null>(null);
  const [scopeError, setScopeError] = useState('');
  const [asset, setAsset] = useState<{ id: string; label: string } | null>(null);
  const [filter, setFilter] = useState('');
  const [values, setValues] = useState<Record<string, string>>({});
  const [body, setBody] = useState('{}');
  const [history, setHistory] = useState(historyDraft);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [copied, setCopied] = useState('');
  const request = useRef<AbortController | null>(null);
  const available = useMemo(() => data ? endpoints(data.schema).filter(endpoint =>
    endpoint.path !== '/history/query' || scopeInfo?.capabilities.includes('history.read')) : [], [data, scopeInfo]);
  const current = available.find(endpoint => endpoint.key === selected);
  const apps = useMemo(() => data?.apps.filter(app => activeApplication(app, now)) || [], [data, now]);
  const app = apps.find(item => item.id === appId);
  const canSearch = !!scopeInfo?.capabilities.includes('signals.read');
  const canAssets = !!scopeInfo?.capabilities.includes('assets.read') &&
    available.some(e => e.key === 'GET /assets') && available.some(e => e.key === 'GET /origins') &&
    available.some(e => e.key === 'GET /assets/{asset_id}/children');
  const canRead = !!scopeInfo?.capabilities.includes('values.read');
  const canHistory = available.some(endpoint => endpoint.key === 'POST /history/query');

  const resetResult = useCallback(() => {
    request.current?.abort();
    request.current = null;
    setPending(false);
    setResult(null);
    setError('');
    setCopied('');
  }, []);

  const denied = useCallback(() => {
    resetResult();
    setAppId('');
    setAsset(null);
    setScopeInfo(null);
    setNotice('Application access changed or was denied. Refresh applications before trying again.');
    setReload(n => n + 1);
  }, [resetResult]);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(serverNowMs()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    if (appId && data && !app) {
      resetResult();
      setAppId('');
      setScopeInfo(null);
      setNotice('The selected application no longer has an active key. Refresh applications.');
    }
  }, [appId, app, data, resetResult]);

  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    setLoadError('');
    Promise.all([
      api<Info>(explorerBase + '/info', { signal: controller.signal, cache: 'no-store' }),
      api<Schema>(explorerBase + '/openapi.json', { signal: controller.signal, cache: 'no-store' }),
      listApplications(controller.signal),
    ]).then(([info, schema, apps]) => {
      if (controller.signal.aborted) return;
      setData({ info, schema, apps: apps.items });
      const options = endpoints(schema);
      const requested = options.find(e => e.key === requestedEndpoint);
      setSelected(requested?.key || options[0]?.key || '');
      const first = requested?.parameters.find(p => p.in === 'path');
      setValues(first && requestedId ? { [first.name]: requestedId } : {});
    }).catch(err => { if (!controller.signal.aborted) setLoadError(message(err)); });
    return () => controller.abort();
  }, [reload, requestedEndpoint, requestedId]);

  useEffect(() => {
    setScopeInfo(null);
    setScopeError('');
    if (!appId || !app) return;
    const controller = new AbortController();
    preview<Info>(appId, { method: 'GET', path: '/capabilities' }, controller.signal).then(info => {
      if (!controller.signal.aborted) setScopeInfo(info);
    }).catch(err => {
      if (controller.signal.aborted) return;
      setScopeError(message(err));
      if (err instanceof ApiError && [401, 403].includes(err.status)) denied();
    });
    return () => controller.abort();
  }, [appId, app, denied]);
  useEffect(() => () => request.current?.abort(), []);

  function selectEndpoint(key: string, point?: Point) {
    resetResult();
    setSelected(key);
    const endpoint = available.find(item => item.key === key);
    const param = endpoint?.parameters.find(p => p.in === 'path');
    setValues(point && param ? { [param.name]: point.id } : {});
    setBody(point ? JSON.stringify({ point_ids: [point.id] }, null, 2) : '{}');
    if (key === 'POST /history/query') setHistory(historyDraft());
    if (point) document.getElementById('endpoint-browser')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function requestParts(endpoint: Endpoint = current!) {
    if (!endpoint) throw new Error('Select an endpoint.');
    const path = resolvePath(endpoint.path, values);
    const query: Record<string, string> = {};
    for (const param of endpoint.parameters.filter(p => p.in === 'query')) {
      const value = values[param.name]?.trim();
      if (param.required && !value) throw new Error('Enter ' + param.name + '.');
      if (value) query[param.name] = value;
    }
    let parsed: object | null = null;
    if (endpoint.method === 'POST' && endpoint.path === '/history/query') {
      if (!canHistory) throw new Error('History access requires history.read.');
      return { path, query, body: validateHistory(history.from, history.to, history.series, history.limit) };
    }
    if (endpoint.method === 'POST') {
      let value: unknown;
      try { value = JSON.parse(body); } catch { throw new Error('Request body must be valid JSON.'); }
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Request body must be a JSON object.');
      parsed = value;
    }
    return { path, query, body: parsed };
  }

  async function execute(method: 'GET' | 'POST', parts: { path: string; query: Record<string, string>; body: object | null }) {
    if (!app) return;
    resetResult();
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    const start = performance.now();
    try {
      const payload = await preview<unknown>(app.id, { method, ...parts }, controller.signal);
      if (!controller.signal.aborted) setResult({ payload, ms: Math.round(performance.now() - start), status: 200 });
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(message(err));
        if (err instanceof ApiError && [401, 403].includes(err.status)) denied();
      }
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  function run() {
    if (!current || !app || pending) return;
    try {
      void execute(current.method, requestParts());
    } catch (err) { setError(message(err)); }
  }

  function readPoint(point: Point) {
    selectEndpoint('GET /points/{point_id}/latest', point);
    void execute('GET', { path: '/points/' + encodeURIComponent(point.id) + '/latest', query: {}, body: null });
  }

  function readHistory(point: Point, mode: HistoryMode) {
    selectEndpoint('POST /history/query');
    setHistory(historyDraft(point, mode));
    document.getElementById('endpoint-browser')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  async function copy(kind: 'url' | 'curl' | 'json') {
    try {
      if (!current) return;
      let text: string;
      if (kind === 'json') {
        if (!result) return;
        text = JSON.stringify(safeExample(result.payload), null, 2);
      } else if (kind === 'curl') {
        text = curlExample(current, window.location.origin);
      } else {
        const parts = requestParts();
        const query = new URLSearchParams(parts.query).toString();
        text = window.location.origin + publicBase + parts.path + (query ? '?' + query : '');
      }
      await navigator.clipboard.writeText(text);
      setCopied(kind);
      setError('');
    } catch (err) { setError(message(err)); }
  }

  if (loadError) return <div role="alert" className="fx-card space-y-3 p-5 text-[13px]"><p>Could not load Explorer. {loadError}</p><Button variant="secondary" onClick={() => setReload(n => n + 1)}>Retry</Button></div>;
  if (!data) return <p role="status" className="py-8 text-[13px] text-[#657794]">Loading API Explorer…</p>;

  return (
    <div className="space-y-5">
      <header><h2 className="text-[18px] font-bold text-[#111B37]">API Explorer</h2>
        <p className="text-[13px] text-[#657794]">Browse the published API using an application's current scope.</p></header>
      {notice && <p role="alert" className="rounded-lg bg-[#FEF2F2] p-3 text-[13px] text-[#A61119]">{notice}</p>}
      <Card title="API connection" action={<a className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-[#D9141D] hover:underline"
        href={explorerBase + '/openapi.json'} target="_blank" rel="noreferrer"><Braces size={16} /> OpenAPI</a>}>
        <div className="grid gap-4 text-[13px] text-[#334568] sm:grid-cols-2 lg:grid-cols-3">
          <div><span className="block text-[#657794]">Base URL</span><code className="break-all">{window.location.origin + publicBase}</code></div>
          <div><span className="block text-[#657794]">Version / installation</span><strong>{data.info.version} · {data.info.role}</strong></div>
          <div><span className="block text-[#657794]">Limits</span>{Object.entries(data.info.limits).map(([key, value]) => <div key={key}>{key}: {value}</div>)}</div>
        </div>
        <div className="mt-4 max-w-md">
          <label htmlFor="explorer-app" className="mb-1 block text-[13px] font-semibold text-[#334568]">Application scope</label>
          <select id="explorer-app" className="fx-input w-full" value={appId} onChange={e => {
            resetResult(); setNotice(''); setAsset(null); setAppId(e.target.value);
          }}>
            <option value="">Select an application with an active key</option>
            {apps.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
          {!apps.length && <p className="mt-2 text-[13px] text-[#657794]">No applications with an active key. <Link className="text-[#D9141D] underline" to="/integrations/applications">Manage applications</Link></p>}
          {scopeInfo && <p className="mt-2 text-[13px] text-[#657794]">Granted capabilities · {scopeInfo.capabilities.join(', ') || 'None'}</p>}
          {scopeError && <p role="alert" className="mt-2 text-[13px] text-[#A61119]">{scopeError}</p>}
          <Button size="sm" variant="ghost" className="mt-2" onClick={() => { resetResult(); setAppId(''); setAsset(null); setNotice(''); setReload(n => n + 1); }}>Refresh applications</Button>
        </div>
      </Card>
      {app && scopeInfo && canAssets && <AssetBrowser key={app.id} applicationId={app.id} onDenied={denied}
        onSelect={(id, label) => setAsset({ id, label })} />}
      {app && scopeInfo && asset && <div className="flex items-center gap-3 text-[13px]">
        <span>Point filter · {asset.label}</span><Button size="sm" variant="outline" onClick={() => setAsset(null)}>Clear asset filter</Button>
      </div>}
      {app && scopeInfo && (canSearch
        ? <PointBrowser key={app.id + ':' + app.scope_revision + ':' + (asset?.id || '')} applicationId={app.id} assetId={asset?.id} canReadLatest={canRead}
            canHistory={canHistory} onLatest={readPoint} onHistory={readHistory} onDenied={denied} />
        : <p className="fx-card p-4 text-[13px] text-[#657794]">Point browsing requires signals.read.</p>)}
      <div id="endpoint-browser">
        <Card title="Endpoint browser" subtitle="Read-only operations from the published schema.">
          <div className="grid gap-5 lg:grid-cols-[minmax(220px,1fr)_minmax(0,2fr)]">
            <div className="min-w-0">
              <input aria-label="Filter endpoints" className="fx-input w-full" value={filter}
                onChange={e => setFilter(e.target.value)} placeholder="Filter endpoints" />
              <div className="mt-3 max-h-[420px] space-y-1 overflow-y-auto">
                {available.filter(e => (e.key + ' ' + (e.operation.summary || '')).toLowerCase().includes(filter.toLowerCase())).map(endpoint => (
                  <button type="button" key={endpoint.key} onClick={() => selectEndpoint(endpoint.key)} aria-pressed={selected === endpoint.key}
                    className={'block w-full rounded-lg border p-2 text-left text-[12px] ' + (selected === endpoint.key ? 'border-[#F5B6B9] bg-[#FEF2F2]' : 'border-transparent hover:bg-[#F1F5FA]')}>
                    <span className="mr-2 font-bold">{endpoint.method}</span><code className="break-all">{endpoint.path}</code>
                  </button>
                ))}
              </div>
            </div>
            <div className="min-w-0 space-y-3">
              {current && <>
                <h3 className="break-all text-[15px] font-bold text-[#111B37]">{current.method} <code>{current.path}</code></h3>
                {current.operation.summary && <p className="text-[13px] text-[#334568]">{current.operation.summary}</p>}
                {current.parameters.map(param => (
                  <label key={param.in + ':' + param.name} className="block text-[13px] text-[#334568]">
                    <span className="mb-1 block font-semibold">{param.name} · {param.in}{param.required ? ' *' : ''}</span>
                    <input className="fx-input w-full" value={values[param.name] || ''} onChange={e => {
                      resetResult(); setValues(old => ({ ...old, [param.name]: e.target.value }));
                    }} />
                  </label>
                ))}
                {current.method === 'POST' && current.path === '/history/query' &&
                  <HistoryEditor value={history} onChange={value => { resetResult(); setHistory(value); }} />}
                {current.method === 'POST' && current.path !== '/history/query' && <label className="block text-[13px] font-semibold text-[#334568]">JSON request body
                  <textarea className="fx-input mt-1 min-h-32 w-full font-mono" value={body} onChange={e => { resetResult(); setBody(e.target.value); }} />
                </label>}
                <div className="flex flex-wrap gap-2">
                  <Button icon={<Play size={15} />} disabled={!app || pending} loading={pending} onClick={run}>Run</Button>
                  <Button variant="secondary" icon={<Copy size={15} />} onClick={() => void copy('url')}>Copy URL</Button>
                  <Button variant="secondary" icon={<Copy size={15} />} onClick={() => void copy('curl')}>Copy example cURL</Button>
                </div>
              </>}
              {error && <p role="alert" className="rounded-lg bg-[#FEF2F2] p-3 text-[13px] text-[#A61119]">{error}</p>}
              {copied && <p role="status" className="flex items-center gap-1 text-[12px] text-[#24633F]"><Check size={14} /> Copied</p>}
              {result && <div className="rounded-lg border border-[#E3EAF3]">
                <div className="flex items-center justify-between border-b border-[#E3EAF3] px-3 py-2 text-[13px] text-[#334568]">
                  <strong>HTTP {result.status} · {result.ms} ms</strong>
                  <Button variant="ghost" size="sm" onClick={() => void copy('json')}>Copy redacted JSON</Button>
                </div>
                {current?.path === '/history/query' && <HistoryResult payload={result.payload} />}
                <pre className="max-h-[420px] overflow-auto p-3 text-[12px] text-[#111B37]">{JSON.stringify(result.payload, null, 2)}</pre>
              </div>}
            </div>
          </div>
        </Card>
      </div>
      <Guide canSearch={canSearch} canRead={canRead} canHistory={canHistory} onBrowse={() => document.getElementById('data-points')?.scrollIntoView({ behavior: 'smooth' })} />
    </div>
  );
}
