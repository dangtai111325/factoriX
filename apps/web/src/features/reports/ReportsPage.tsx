import React, { useEffect, useState } from 'react';
import { Link, Navigate, NavLink, Outlet } from 'react-router-dom';
import { PageHeader } from '../../components/common/SelectionControls';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { ReportBuilder, ScopeEditor } from './ReportBuilder';
import { ReportSchedules } from './ReportSchedules';
import { downloadReport, generateReport, reportError, reportUrl, reportWrite, useReportAccess } from './reportApi';
import { displayUtc, scopeIsNarrower, templateLabels } from './reportModel';
import { PageControls, RangeInputs, RangeText, useReportPage } from './reportUi';
import type { ReportInfo, ReportRun, ReportTemplate, Scope, TimeRange } from './reportTypes';

export function ReportsLayout() {
  const { info, loading } = useReportAccess();
  if (loading) return <p role="status">Checking report access…</p>;
  if (!info?.capabilities.includes('reports.read')) return <Card title="Reports unavailable"><p>Report access is unavailable for this account or installation.</p></Card>;
  const tabs = [{ path: '/reports/library', label: 'Report Library' }, { path: '/reports/generated', label: 'Generated Reports' },
    { path: '/reports/schedules', label: 'Schedules' }];
  return <div className="space-y-4">
    <PageHeader title="Reports" subtitle="Manage templates, generated reports and schedules." />
    <nav aria-label="Reports" className="flex flex-wrap gap-2 border-b border-fx-border pb-2">
      {tabs.map(t => <NavLink key={t.path} to={t.path} className={({ isActive }) =>
        'rounded-control px-3 py-2 text-[13px] font-semibold ' + (isActive ? 'bg-fx-bg-soft text-[#1D63BD]' : 'text-fx-muted hover:bg-fx-bg-soft')}>{t.label}</NavLink>)}
    </nav><Outlet />
  </div>;
}
function GeneratePanel({ template, info, onClose, onGenerated }: { template: ReportTemplate; info: ReportInfo; onClose: () => void; onGenerated: (run: ReportRun) => void }) {
  const [range, setRange] = useState<TimeRange | null>(null);
  const [override, setOverride] = useState(false);
  const [scope, setScope] = useState<Scope>(template.scope);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function submit() {
    if (!range) return;
    if (override && !scopeIsNarrower(template.scope, scope)) {
      setError('The run scope must remain within the saved template scope.'); return;
    }
    setBusy(true); setError('');
    try { onGenerated(await generateReport({ template_id: template.id, expected_revision: template.revision,
      range: { ...range, timezone: template.timezone }, scope: override ? scope : null })); }
    catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  return <Card title={'Generate · ' + template.name} subtitle={'Template revision ' + template.revision}>
    <div className="space-y-3 text-[13px]"><p>Uses the saved template scope and timezone {template.timezone}.</p>
      <label className="flex items-center gap-2"><input type="checkbox" checked={override} onChange={e => setOverride(e.target.checked)} /> Adjust scope for this run only</label>
      {override && <ScopeEditor scope={scope} onChange={setScope} />}
      <RangeInputs maxDays={info.limits.max_window_days} onRange={setRange} />
      {error && <p role="alert">{error}</p>}
      <div className="flex gap-2"><Button disabled={!range || busy} onClick={() => void submit()}>Queue report</Button>
        <Button variant="outline" disabled={busy} onClick={onClose}>Cancel</Button></div>
    </div>
  </Card>;
}
function Library({ info }: { info: ReportInfo }) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState<ReportTemplate | 'new' | null>(null);
  const [generating, setGenerating] = useState<ReportTemplate | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const { page, loading, error: loadError } = useReportPage<ReportTemplate>(
    reportUrl('/templates', { q: query.trim(), limit: '50', cursor: cursors[cursors.length - 1] }), refresh);
  async function duplicate(item: ReportTemplate) {
    setBusy(true); setError('');
    try {
      const copy = await reportWrite<ReportTemplate>('/templates/' + encodeURIComponent(item.id) + '/duplicate', { expected_revision: item.revision });
      setEditing(copy); setRefresh(n => n + 1); setNotice('Template duplicated.');
    } catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  if (editing) return <ReportBuilder key={editing === 'new' ? 'new' : editing.id} existing={editing === 'new' ? undefined : editing} info={info}
    onCancel={() => setEditing(null)} onSaved={() => { setEditing(null); setRefresh(n => n + 1); setNotice('Template saved.'); }} />;
  return <div className="space-y-4">
    {generating && <GeneratePanel template={generating} info={info} onClose={() => setGenerating(null)}
      onGenerated={run => { setGenerating(null); setNotice('Report queued · ' + run.id); }} />}
    <Card title="Report Library" subtitle="Manage versioned report templates and generate reports from saved revisions."
      action={info.capabilities.includes('reports.manage') && <Button size="sm" onClick={() => { setEditing('new'); setGenerating(null); }}>New template</Button>}>
      <div className="space-y-3">
        <SearchField label="Search report templates" placeholder="Template name" value={query} onChange={q => { setQuery(q); setCursors([null]); }} />
        {loading && <p role="status">Loading templates…</p>}{(error || loadError) && <p role="alert">{error || loadError}</p>}
        {notice && <p role="status">{notice} <Link to="/reports/generated" className="underline">Generated Reports</Link></p>}
        {page && !page.items.length && <p>No templates match this search.</p>}
        <div className="overflow-x-auto"><table className="w-full text-left text-[13px]">
          <thead><tr className="border-b border-fx-border text-xs text-fx-muted"><th className="py-2">Template</th><th>Type</th><th>Revision</th><th>Updated</th><th>Actions</th></tr></thead>
          <tbody>{page?.items.map(item => <tr key={item.id} className="border-b border-fx-border align-top">
            <td className="py-3 pr-3"><strong>{item.name}</strong><p className="text-xs text-fx-muted">{item.description}</p></td>
            <td className="pr-3">{templateLabels[item.template_kind]}</td><td className="pr-3">{item.revision}</td>
            <td className="pr-3 text-xs">{displayUtc(item.updated_at)}</td>
            <td><div className="flex flex-wrap gap-1">
              {item.can_edit && info.capabilities.includes('reports.manage') && <>
                <Button size="sm" variant="outline" onClick={() => { setEditing(item); setGenerating(null); }}>Edit</Button>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => void duplicate(item)}>Duplicate</Button></>}
              {item.can_generate && info.capabilities.includes('reports.generate') && <Button size="sm" onClick={() => setGenerating(item)}>Generate</Button>}
            </div></td>
          </tr>)}</tbody>
        </table></div>
        <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
      </div>
    </Card>
  </div>;
}
function Runs({ info }: { info: ReportInfo }) {
  const [state, setState] = useState('');
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [refresh, setRefresh] = useState(0);
  const [selected, setSelected] = useState<ReportRun | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const { page, loading, error: loadError } = useReportPage<ReportRun>(reportUrl('/runs', { state, q: query.trim(), limit: '50', cursor: cursors[cursors.length - 1] }), refresh);
  useEffect(() => {
    if (!page?.items.some(r => r.state === 'QUEUED' || r.state === 'GENERATING')) return;
    const timer = window.setInterval(() => setRefresh(n => n + 1), 5000);
    return () => window.clearInterval(timer);
  }, [page]);
  async function action(run: ReportRun, kind: 'cancel' | 'regenerate') {
    setBusy(true); setError('');
    try {
      const result = await reportWrite<ReportRun>('/runs/' + encodeURIComponent(run.id) + '/' + kind, {});
      setSelected(result); setNotice(kind === 'cancel' ? 'Cancellation requested.' : 'New report version queued.'); setRefresh(n => n + 1);
    } catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  async function download(run: ReportRun, format: 'pdf' | 'csv') {
    setError('');
    try { await downloadReport(run.id, format); } catch (err) { setError(reportError(err)); }
  }
  return <Card title="Generated Reports" subtitle="Inspect report state, coverage, issues and available artifacts."
    action={<Button size="sm" variant="outline" onClick={() => setRefresh(n => n + 1)}>Refresh</Button>}>
    <div className="space-y-3 text-[13px]">
      <div className="grid gap-2 sm:grid-cols-2"><SearchField label="Search reports" placeholder="Report name" value={query} onChange={q => { setQuery(q); setCursors([null]); }} />
        <label className="text-xs">State<select className="fx-input mt-1" value={state} onChange={e => { setState(e.target.value); setCursors([null]); }}>
          <option value="">All states</option>{['QUEUED', 'GENERATING', 'COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED'].map(s => <option key={s}>{s}</option>)}</select></label></div>
      {(error || loadError) && <p role="alert">{error || loadError}</p>}{notice && <p role="status">{notice}</p>}
      {loading && <p role="status">Loading reports…</p>}{page && !page.items.length && <p>No generated reports match.</p>}
      {selected && <div className="space-y-2 rounded-card border border-fx-border p-3">
        <div className="flex justify-between"><strong>{selected.template_name} · v{selected.version}</strong><Button size="sm" variant="ghost" onClick={() => setSelected(null)}>Close</Button></div>
        <p className="break-all">{selected.id} · template revision {selected.template_revision}</p><RangeText range={selected.range} />
        {selected.coverage && <p>Coverage · {selected.coverage.valid_sources}/{selected.coverage.required_sources} sources · {selected.coverage.time_fraction === null ? 'Time coverage unknown' : Math.round(selected.coverage.time_fraction * 100) + '%'}</p>}
        {selected.issues.map((issue, i) => <p key={i}>{issue.code} · {issue.message}</p>)}
        {selected.previous_run_id && <p className="break-all">Previous run · {selected.previous_run_id}</p>}
        {selected.artifacts.map(a => <p key={a.format} className="break-all text-xs">{a.format.toUpperCase()} · {a.bytes} bytes · SHA-256 {a.sha256}</p>)}
      </div>}
      <div className="overflow-x-auto"><table className="w-full text-left"><thead><tr className="border-b border-fx-border text-xs text-fx-muted">
        <th className="py-2">Report</th><th>Range</th><th>State</th><th>Actions</th></tr></thead>
        <tbody>{page?.items.map(run => <tr key={run.id} className="border-b border-fx-border align-top">
          <td className="py-3 pr-3"><strong>{run.template_name}</strong><p className="text-xs text-fx-muted">v{run.version} · {displayUtc(run.created_at)}</p></td>
          <td className="pr-3 text-xs"><RangeText range={run.range} /></td>
          <td className="pr-3"><Badge variant={run.state === 'FAILED' ? 'error' : run.state === 'PARTIAL' ? 'warning' : 'neutral'}>{run.state}</Badge></td>
          <td><div className="flex flex-wrap gap-1">
            <Button size="sm" variant="outline" onClick={() => setSelected(run)}>Details</Button>
            {run.can_download && info.capabilities.includes('reports.download') && run.artifacts.filter(a => a.available).map(a =>
              <Button key={a.format} size="sm" variant="outline" onClick={() => void download(run, a.format)}>{a.format.toUpperCase()}</Button>)}
            {run.can_cancel && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void action(run, 'cancel')}>Cancel</Button>}
            {run.can_regenerate && info.capabilities.includes('reports.generate') && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void action(run, 'regenerate')}>Regenerate</Button>}
          </div></td>
        </tr>)}</tbody></table></div>
      <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
    </div>
  </Card>;
}
export function ReportLibraryPage() { const { info } = useReportAccess(); return info ? <Library info={info} /> : null; }
export function ReportRunsPage() { const { info } = useReportAccess(); return info ? <Runs info={info} /> : null; }
export function ReportSchedulesPage() { const { info } = useReportAccess(); return info ? <ReportSchedules info={info} /> : null; }
export function ReportsRoot() { return <Navigate to="/reports/library" replace />; }
