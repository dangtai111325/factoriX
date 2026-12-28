import { TextArea as TextAreaControl } from '../../components/common/FormControls';
import { TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Braces, Check, Copy, Play, RefreshCw, Search } from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, ApiError } from '../../api/client';
import { InlineNotice } from '../../components/common/InlineNotice';
import { SearchField } from '../../components/common/SearchPicker';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { StatusBadge } from '../../components/common/StatusBadge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { serverNowMs } from '../../lib/serverClock';
import { listApplications, permissionLabels, type Application } from './applicationsApi';
import { activeApplication, explorerBase, preview, type Point } from './explorerApi';
import { curlExample, safeExample } from './explorerExamples';
import { isAggregate, isHistoryPost, endpoints, endpointGroup, endpointPermitted, publicBase, resolvePath, type Endpoint, type Schema } from './explorerModel';
import { LatestReadings } from './LatestReadings';
import { PointBrowser } from './PointBrowser';
import { AssetBrowser } from './AssetBrowser';
import { ModelBrowser } from './ModelBrowser';
import { DashboardBrowser } from './DashboardBrowser';
import { StreamGuide } from './StreamGuide';
import { MonitoringPanel } from './MonitoringPanel';
import { HistoryEditor, historyDraft } from './HistoryEditor';
import { validateHistory, validateAggregate, inputUtc, historyModes, type HistoryMode } from './explorerHistory';

type Info = { version: string; role: string; capabilities: string[]; limits: Record<string, number> };
type Load = { info: Info; schema: Schema; apps: Application[] };
type Result = { payload: unknown; ms: number; status: number };

function message(error: unknown) {
  return error instanceof ApiError ? error.status + ' · ' + error.message : error instanceof Error ? error.message : 'Request failed.';
}

function Guide({ canSearch, canRead, canHistory, onBrowse }: { canSearch: boolean; canRead: boolean; canHistory: boolean; onBrowse: () => void }) {
  return (
    <Card title="Connection guide" subtitle="Data API v1">
      <ol className="list-decimal space-y-2 pl-5 text-[13px] text-fx-body">
        <li>Choose an application with an active key. Its current grants determine the data returned here.</li>
        {canSearch && <li>Search data points by name or code. Check origin, asset, unit and point ID before selecting a source.</li>}
        {canRead && <li>Read the latest value and check quality, freshness, usable and age before using it.</li>}
        {canHistory && <li>For history, select a supported mode and a UTC window. Review coverage and gaps, then follow the cursor for each series. Aggregates use complete windows without cursors.</li>}
        <li>For an external client, use the base URL and a separately issued application key stored in the client’s secret store. Send it as a Bearer credential.</li>
        <li>Follow the next cursor when listing points. Restart at the first page if the catalog or scope changes.</li>
      </ol>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        {canSearch && <Button variant="secondary" size="sm" icon={<Search size={14} />} onClick={onBrowse}>Browse points</Button>}
        <Link className="text-[13px] font-semibold text-fx-primary hover:underline" to="/integrations/applications">Manage applications</Link>
      </div>
      <p className="mt-3 text-[12px] text-fx-muted">Copied examples redact values and identifiers. Never paste credentials into a URL or example.</p>
    </Card>
  );
}

function HistoryResult({ payload }: { payload: unknown }) {
  if (!payload || typeof payload !== 'object' || !('series' in payload) || !Array.isArray(payload.series)) return null;
  const series = payload.series.filter((row): row is Record<string, unknown> => !!row && typeof row === 'object');
  const samples = series.reduce((total, row) => total + (Array.isArray(row.points) ? row.points.length : 0), 0);
  const more = series.some(row => typeof row.next_cursor === 'string' && row.next_cursor.length > 0);
  return <div className="space-y-2 p-3 text-[13px] text-fx-body">
    <p>{series.length} series · {samples} returned samples</p>
    {series.map((row, index) => {
      const gaps = row.gaps && typeof row.gaps === 'object' ? row.gaps as Record<string, unknown> : {};
      const coverage = typeof gaps.coverage_pct === 'number' ? gaps.coverage_pct + '%' : 'unknown';
      const count = typeof gaps.gap_count === 'number' ? String(gaps.gap_count) : 'unknown';
      return <p key={index} className="break-all">{String(row.mode || 'Mode unknown')} · coverage {coverage} · gaps {count}</p>;
    })}
    {samples === 0 && <p>No samples returned for this window. Check the selected mode, retention and scope.</p>}
    {more && <p>More results are available. Reuse each series cursor with the same window, limit and application.</p>}
    <p className="text-fx-muted">Review reported coverage and gaps before using the result.</p>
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
  const [aggregateMethod, setAggregateMethod] = useState('avg');
  const [bucketMs, setBucketMs] = useState('60000');
  const [singleMode, setSingleMode] = useState<HistoryMode>('operational');
  const [singleCursor, setSingleCursor] = useState('');
  const [singleModes, setSingleModes] = useState<HistoryMode[]>([]);
  const [availabilityMessage, setAvailabilityMessage] = useState('');
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [copied, setCopied] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const available = useMemo(() => data ? endpoints(data.schema).filter(endpoint =>
    endpointPermitted(endpoint.path, scopeInfo?.capabilities || [])) : [], [data, scopeInfo]);
  const current = available.find(endpoint => endpoint.key === selected);
  const apps = useMemo(() => data?.apps.filter(app => activeApplication(app, now)) || [], [data, now]);
  const app = apps.find(item => item.id === appId);
  const canSearch = !!scopeInfo?.capabilities.includes('signals.read');
  const canAssets = !!scopeInfo?.capabilities.includes('assets.read') &&
    available.some(e => e.key === 'GET /assets') && available.some(e => e.key === 'GET /origins') &&
    available.some(e => e.key === 'GET /assets/{asset_id}/children');
  const metrics = (['health', 'statistics', 'storage'] as const).filter(metric =>
    available.some(e => e.key === 'GET /system/' + metric));
  const canDashboards = available.some(e => e.key === 'GET /dashboards') &&
    available.some(e => e.key === 'GET /dashboards/{dashboard_id}/sources');
  const canModels = !!scopeInfo?.capabilities.includes('models.read') &&
    available.some(e => e.key === 'GET /models') && available.some(e => e.key === 'GET /models/{model_id}/fields');
  const canRead = !!scopeInfo?.capabilities.includes('values.read');
  const canHistory = available.some(endpoint => endpoint.key === 'POST /history/query');
  const groups = useMemo(() => {
    const result = new Map<string, Endpoint[]>();
    for (const endpoint of available) {
      if (!(endpoint.key + ' ' + (endpoint.operation.summary || '')).toLowerCase().includes(filter.toLowerCase())) continue;
      const group = endpointGroup(endpoint.path);
      result.set(group, [...(result.get(group) || []), endpoint]);
    }
    return Array.from(result.entries());
  }, [available, filter]);


  const resetResult = useCallback(() => {
    request.current?.abort();
    request.current = null;
    setPending(false);
    setResult(null);
    setError('');
    setCopied('');
  }, []);

  useEffect(() => {
    if (available.length && !available.some(endpoint => endpoint.key === selected)) {
      resetResult();
      setSelected(available[0].key);
      setValues({});
    }
  }, [available, selected, resetResult]);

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
    const controller = new AbortController();
    setSingleModes([]); setAvailabilityMessage('');
    const pointId = values.point_id || '';
    if (!appId || current?.path !== '/points/{point_id}/history' ||
      !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(pointId)) return () => controller.abort();
    if (!available.some(e => e.key === 'GET /points/{point_id}/history/availability')) return () => controller.abort();
    const timer = window.setTimeout(() => {
      setAvailabilityMessage('Checking history availability…');
      preview<{ modes: { mode: string }[]; reason: string | null }>(appId, {
        method: 'GET', path: '/points/' + pointId + '/history/availability',
      }, controller.signal).then(result => {
        if (controller.signal.aborted) return;
        const modes = historyModes(result.modes.map(item => item.mode));
        setSingleModes(modes);
        if (modes.length) setSingleMode(modes[0]);
        setAvailabilityMessage(modes.length ? '' : 'No history mode available. ' + (result.reason || ''));
      }).catch(err => { if (!controller.signal.aborted) setAvailabilityMessage(message(err)); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [appId, current, values.point_id, available]);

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
    if (endpoint.path === '/points/{point_id}/history') {
      if (!singleModes.includes(singleMode)) throw new Error('Select a point with an available history mode.');
      const from = inputUtc(history.from), to = inputUtc(history.to);
      const limit = Number(history.limit);
      if (from >= to || Date.parse(to) - Date.parse(from) > 31 * 86400_000) throw new Error('Choose a positive UTC window of at most 31 days.');
      if (!/^\d+$/.test(history.limit) || limit < 1 || limit > 1000) throw new Error('Limit must be 1–1000.');
      return { path, query: { from, to, mode: singleMode, limit: String(limit), ...(singleCursor ? { cursor: singleCursor } : {}) }, body: null };
    }
    const query: Record<string, string> = {};
    for (const param of endpoint.parameters.filter(p => p.in === 'query')) {
      const value = values[param.name]?.trim();
      if (param.required && !value) throw new Error('Enter ' + param.name + '.');
      if (value) query[param.name] = value;
    }
    let parsed: object | null = null;
    if (endpoint.method === 'POST' && isAggregate(endpoint.path)) {
      if (!scopeInfo?.capabilities.includes('history.read')) throw new Error('History access requires history.read.');
      return { path, query, body: validateAggregate(history.from, history.to, history.series, history.limit, aggregateMethod, bucketMs) };
    }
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
    if (!current || !app || !scopeInfo || pending) return;
    try {
      void execute(current.method, requestParts());
    } catch (err) { setError(message(err)); }
  }

  function readPoint(point: Point) {
    selectEndpoint('GET /points/{point_id}/latest', point);
    void execute('GET', { path: '/points/' + encodeURIComponent(point.id) + '/latest', query: {}, body: null });
    document.getElementById('endpoint-browser')?.scrollIntoView({ block: 'start' });
  }

  function inspectEndpoint(key: string, id: string) {
    const endpoint = available.find(item => item.key === key);
    const param = endpoint?.parameters.find(item => item.in === 'path');
    if (!endpoint || !param) return;
    selectEndpoint(key);
    setValues({ [param.name]: id });
    void execute('GET', { path: resolvePath(endpoint.path, { [param.name]: id }), query: {}, body: null });
    document.getElementById('endpoint-browser')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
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
  if (!data) return <Card><RemoteLoadingState subject="API Explorer" /></Card>;

  return (
    <div className="space-y-4">
      {notice && <InlineNotice tone="warning">{notice}</InlineNotice>}
      <Card title="Application scope" action={<Button variant="outline" size="sm" icon={<RefreshCw size={14} />}
        onClick={() => {
          resetResult(); setAppId(''); setAsset(null); setScopeInfo(null); setScopeError(''); setNotice(''); setReload(n => n + 1);
        }}>Refresh applications</Button>}>
        <div className="flex flex-wrap items-center gap-3">
          <SelectControl aria-label="Application scope" id="explorer-app" className="w-full max-w-md" value={appId} onChange={e => {
            resetResult(); setNotice(''); setAsset(null); setScopeInfo(null); setScopeError(''); setAppId(e.target.value);
          }}>
            <option value="">Select an application with an active key</option>
            {apps.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </SelectControl>
          {app && scopeInfo && <StatusBadge status="ACTIVE" label="Access verified" />}
          {app && !scopeInfo && !scopeError && <span role="status">Checking access…</span>}
          <Link className="font-semibold text-fx-primary hover:underline" to="/integrations/applications">Manage applications</Link>
        </div>
        {!apps.length && <InlineNotice tone="info" className="mt-3">Create or enable an application and issue a key to explore its data.</InlineNotice>}
        {scopeInfo && <p className="mt-3 text-fx-muted">
          {scopeInfo.capabilities.map(key => permissionLabels[key] || key).join(' · ') || 'No read permissions'}
        </p>}
        {scopeError && <InlineNotice className="mt-3">{scopeError}</InlineNotice>}
        <details className="mt-3 border-t border-fx-border pt-3">
          <summary className="cursor-pointer font-semibold text-fx-ink">API connection · {data.info.version} · {data.info.role}</summary>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <code className="break-all text-[12px]">{window.location.origin + publicBase}</code>
            <a className="inline-flex items-center gap-1.5 font-semibold text-fx-primary hover:underline"
              href={explorerBase + '/openapi.json'} target="_blank" rel="noreferrer"><Braces size={15} /> OpenAPI</a>
          </div>
          <dl className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {Object.entries(data.info.limits).map(([key, value]) => <div key={key} className="flex gap-2">
              <dt className="text-[12px] text-fx-muted">{key.replace(/_/g, ' ')}</dt><dd>{value}</dd>
            </div>)}
          </dl>
        </details>
      </Card>
      {app && scopeInfo && canAssets && <AssetBrowser key={app.id} applicationId={app.id} onDenied={denied}
        onSelect={(id, label) => setAsset({ id, label })} />}
      {app && scopeInfo && asset && <div className="flex items-center gap-3 text-[13px]">
        <span>Point filter · {asset.label}</span><Button size="sm" variant="outline" onClick={() => setAsset(null)}>Clear asset filter</Button>
      </div>}
      {app && scopeInfo && (canSearch
        ? <PointBrowser key={app.id + ':' + app.scope_revision + ':' + (asset?.id || '')} applicationId={app.id} assetId={asset?.id} canReadLatest={canRead}
            canHistory={canHistory} onLatest={readPoint} onHistory={readHistory} onDenied={denied} />
        : <InlineNotice tone="info">This application needs Signal details permission to browse points.</InlineNotice>)}

      {app && scopeInfo && metrics.length > 0 && <MonitoringPanel key={app.id + ':' + app.scope_revision}
        applicationId={app.id} metrics={metrics} onDenied={denied} />}
      {app && scopeInfo && canDashboards && <DashboardBrowser key={app.id + ':' + app.scope_revision} applicationId={app.id}
        onDenied={denied} onPoint={canRead && available.some(e => e.key === 'GET /points/{point_id}/latest')
          ? id => inspectEndpoint('GET /points/{point_id}/latest', id) : undefined} />}
      {app && scopeInfo && canModels && <ModelBrowser key={app.id + ':' + app.scope_revision}
        applicationId={app.id} canReadValues={canRead && available.some(e => e.key === 'GET /models/{model_id}/latest')} onDenied={denied}
        onSchema={available.some(e => e.key === 'GET /models/{model_id}/schema') ? id => inspectEndpoint('GET /models/{model_id}/schema', id) : undefined}
        onPoint={canRead && available.some(e => e.key === 'GET /points/{point_id}/latest') ? id => inspectEndpoint('GET /points/{point_id}/latest', id) : undefined} />}
      <div id="endpoint-browser">
        <Card title="Endpoint browser" subtitle="Read-only operations from the published schema.">
          <div className="grid gap-5 lg:grid-cols-[minmax(220px,1fr)_minmax(0,2fr)]">
            <div className="min-w-0">
              <SearchField label="Filter endpoints" value={filter} onChange={setFilter} placeholder="Filter endpoints" />
              <div className="mt-3 max-h-[420px] space-y-1 overflow-y-auto">
                {groups.map(([group, items]) => <section key={group}>
                  <h4 className="px-2 py-1 text-[12px] font-bold uppercase text-fx-muted">{group}</h4>
                  {items.map(endpoint => <button type="button" key={endpoint.key} onClick={() => selectEndpoint(endpoint.key)} aria-pressed={selected === endpoint.key}
                    className={'block w-full rounded-control border p-2 text-left text-[12px] ' + (selected === endpoint.key ? 'border-fx-primary bg-fx-primary-tint' : 'border-transparent hover:bg-fx-bg-soft')}>
                    <span className="mr-2 font-bold">{endpoint.method}</span><code className="break-all">{endpoint.path}</code>
                  </button>)}
                </section>)}
                {!groups.length && <p className="p-2 text-[12px] text-fx-muted">No endpoints match this filter.</p>}
              </div>
            </div>
            <div className="min-w-0 space-y-3">
              {!app && <InlineNotice tone="info">Choose an application above to run a request.</InlineNotice>}
              {current && <>
                <h3 className="break-all text-[14px] font-bold text-fx-ink">{current.method} <code>{current.path}</code></h3>
                {current.operation.summary && <p className="text-[13px] text-fx-body">{current.operation.summary}</p>}
                {current.parameters.filter(param => current.path !== '/points/{point_id}/history' || param.in === 'path').map(param => (
                  <label key={param.in + ':' + param.name} className="fx-field-label block">
                    <span className="mb-1 block">{param.name} · {param.in}{param.required ? ' *' : ''}</span>
                    <InputControl className="w-full" value={values[param.name] || ''} onChange={e => {
                      resetResult(); setValues(old => ({ ...old, [param.name]: e.target.value }));
                    }} />
                  </label>
                ))}
                {current.path === '/points/{point_id}/history' && <fieldset className="space-y-2 rounded-control border border-fx-border p-3">
                  <legend className="px-1 text-[13px] font-semibold">History window</legend>
                  {(['from', 'to'] as const).map(field => <label key={field} className="fx-field-label block">
                    {field === 'from' ? 'From (UTC)' : 'To (UTC, exclusive)'}
                    <InputControl type="datetime-local" className="mt-1 w-full" value={history[field]}
                      onChange={e => { resetResult(); setHistory(old => ({ ...old, [field]: e.target.value })); setSingleCursor(''); }} />
                  </label>)}
                  <label className="fx-field-label block">Mode
                    <SelectControl className="mt-1 w-full" value={singleModes.length ? singleMode : ''}
                      onChange={e => { resetResult(); setSingleMode(e.target.value as HistoryMode); setSingleCursor(''); }}>
                      {!singleModes.length && <option value="">Select an available point first</option>}
                      {singleModes.map(mode => <option key={mode}>{mode}</option>)}
                    </SelectControl>
                  </label>
                  <label className="fx-field-label block">Limit
                    <InputControl type="number" min={1} max={1000} className="mt-1 w-full" value={history.limit}
                      onChange={e => { resetResult(); setHistory(old => ({ ...old, limit: e.target.value })); setSingleCursor(''); }} />
                  </label>
                  <label className="fx-field-label block">Cursor (optional)
                    <InputControl className="mt-1 w-full" maxLength={2048} value={singleCursor}
                      onChange={e => { resetResult(); setSingleCursor(e.target.value); }} />
                  </label>
                  {availabilityMessage && <p role="status" className="text-xs text-fx-muted">{availabilityMessage}</p>}
                  <p className="text-xs text-fx-muted">Use a mode from the point's history availability. Cursors belong to the original window.</p>
                </fieldset>}
                {current.method === 'POST' && isHistoryPost(current.path) &&
                  <HistoryEditor value={history} onChange={value => { resetResult(); setHistory(value); }} />}
                {current.path === '/history/aggregate/details' && (
                  <p className="text-xs text-slate-600">Each interval shows observed, usable and excluded samples. An incomplete interval has no result, even if some samples are good.</p>
                )}
                {isAggregate(current.path) && <div className="grid gap-2 sm:grid-cols-2">
                  <label className="fx-field-label">Method
                    <SelectControl className="mt-1 w-full" value={aggregateMethod} onChange={e => { resetResult(); setAggregateMethod(e.target.value); }}>
                      {['min', 'max', 'sum', 'avg', 'count'].map(method => <option key={method}>{method}</option>)}
                    </SelectControl>
                  </label>
                  <label className="fx-field-label">Bucket size (ms)
                    <InputControl type="number" min={1000} max={86400000} className="mt-1 w-full" value={bucketMs}
                      onChange={e => { resetResult(); setBucketMs(e.target.value); }} />
                  </label>
                </div>}
                {current.method === 'POST' && !isHistoryPost(current.path) && <label className="fx-field-label block">JSON request body
                  <TextAreaControl className="mt-1 min-h-32 w-full" value={body} onChange={e => { resetResult(); setBody(e.target.value); }} />
                </label>}
                <div className="flex flex-wrap gap-2">
                  <Button icon={<Play size={15} />} disabled={!app || !scopeInfo || pending} loading={pending} onClick={run}>Run</Button>
                  <Button variant="secondary" icon={<Copy size={15} />} onClick={() => void copy('url')}>Copy URL</Button>
                  <Button variant="secondary" icon={<Copy size={15} />} onClick={() => void copy('curl')}>Copy example cURL</Button>
                </div>
              </>}
              {error && <InlineNotice>{error}</InlineNotice>}
              {copied && <p role="status" className="flex items-center gap-1 text-[12px] text-[#24633F]"><Check size={14} /> Copied</p>}
              {result && <div className="rounded-control border border-fx-border">
                <div className="flex items-center justify-between border-b border-fx-border px-3 py-2 text-[13px] text-fx-body">
                  <span><StatusBadge status="GOOD" label="Request completed" /> · {result.ms} ms</span>
                  <Button variant="ghost" size="sm" icon={<Copy size={14} />} onClick={() => void copy('json')}>Copy redacted JSON</Button>
                </div>
                {current?.path.endsWith('/latest') && current.path.startsWith('/points/') && <LatestReadings payload={result.payload} />}
                {current?.path === '/history/query' && <HistoryResult payload={result.payload} />}
                <details className="p-3">
                  <summary className="cursor-pointer text-[12px] font-semibold">Response JSON · HTTP {result.status}</summary>
                  <pre className="max-h-[420px] overflow-auto py-3 text-[12px] text-fx-ink">{JSON.stringify(result.payload, null, 2)}</pre>
                </details>
              </div>}
            </div>
          </div>
        </Card>
      </div>
      {app && scopeInfo && canRead && scopeInfo.limits.stream_points > 0 && <StreamGuide limits={scopeInfo.limits} />}
      <Guide canSearch={canSearch} canRead={canRead} canHistory={canHistory} onBrowse={() => document.getElementById('data-points')?.scrollIntoView({ behavior: 'smooth' })} />
    </div>
  );
}
