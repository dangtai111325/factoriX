import { canOpenReportSchedules } from './reportNavigation';
import { Checkbox as CheckboxControl, Select as SelectControl } from '../../components/common/FormControls';
import { DataTable } from '../../components/common/DataTable';
import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useEffect, useState } from 'react';
import { Link, Navigate, Outlet, useMatch } from 'react-router-dom';
import { CalendarClock, ChevronLeft, Copy, Download, FileText, Pencil, Plus, RefreshCw } from 'lucide-react';
import { FeaturePage } from '../../components/common/FeaturePage';
import { Badge } from '../../components/common/Badge';
import { Button, buttonClassName } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { ReportBuilder, ScopeEditor } from './ReportBuilder';
import { issueLabel, stateLabels } from './reportLabels';
import { ReportSchedules } from './ReportSchedules';
import { downloadReport, generateReport, reportError, reportUrl, reportWrite, useReportAccess } from './reportApi';
import { displayUtc, missingWindow, timeCoverage, scopeIsNarrower, templateLabels } from './reportModel';
import { PageControls, RangeInputs, RangeText, useReportPage } from './reportUi';
import type { ReportInfo, ReportRun, ReportTemplate, Scope, TimeRange } from './reportTypes';

export function ReportsLayout() {
  const { info, loading } = useReportAccess();
  const schedules = useMatch('/reports/schedules');
  if (loading) return <p className="py-2 text-[13px] text-fx-muted" role="status">Checking report access…</p>;
  if (!info?.capabilities.includes('reports.read')) return <Card title="Reports unavailable"><p>Report access is unavailable for this account or installation.</p></Card>;
  return (
    <FeaturePage title="Reports" action={schedules && (
      <Link to="/reports/library" className={buttonClassName('outline', 'sm')}>
        <ChevronLeft size={14} aria-hidden="true" />Back to Report Library
      </Link>
    )}>
      <Outlet />
    </FeaturePage>
  );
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
      <label className="flex items-center gap-2"><CheckboxControl checked={override} onChange={e => setOverride(e.target.checked)} /> Adjust scope for this run only</label>
      {override && <ScopeEditor scope={scope} onChange={setScope} />}
      <RangeInputs maxDays={info.limits.max_window_days} onRange={setRange} />
      {error && <InlineNotice>{error}</InlineNotice>}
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
      action={<>
        {canOpenReportSchedules(info.capabilities) && (
          <Link to="/reports/schedules" className={buttonClassName('outline', 'sm')}>
            <CalendarClock size={14} aria-hidden="true" />Schedules
          </Link>
        )}
        {info.capabilities.includes('reports.manage') && <Button size="sm" icon={<Plus size={14} />} onClick={() => { setEditing('new'); setGenerating(null); }}>New template</Button>}
      </>}>
      <div className="space-y-3">
        <div className="max-w-sm"><SearchField label="Search report templates" placeholder="Template name" value={query} onChange={q => { setQuery(q); setCursors([null]); }} /></div>
        {loading && <p className="py-2 text-[13px] text-fx-muted" role="status">Loading templates…</p>}{(error || loadError) && <InlineNotice>{error || loadError}</InlineNotice>}
        {notice && <InlineNotice tone="success">{notice} <Link to="/reports/generated" className="ml-1 font-semibold underline underline-offset-2">Generated Reports</Link></InlineNotice>}
        {!loading && !loadError && page && !page.items.length && <p role="status" className="py-6 text-center text-fx-muted">
          {cursors.length > 1 ? 'No more templates on this page.' : query.trim() ? 'No templates match this search.'
            : info.capabilities.includes('reports.manage') ? 'No templates yet. Choose New template to define a report.'
            : 'No report templates are available.'}
        </p>}
        {!!page?.items.length && <DataTable<ReportTemplate> label="Report templates" rows={page.items} rowKey={item => item.id} minWidth={760}
          columns={[
            { key: 'name', label: 'Template', className: 'max-w-sm [overflow-wrap:anywhere]', render: item => <><strong className="font-semibold text-fx-ink">{item.name}</strong><p className="text-xs text-fx-muted">{item.description}</p></> },
            { key: 'kind', label: 'Type', render: item => templateLabels[item.template_kind] },
            { key: 'revision', label: 'Revision', className: 'tabular-nums', render: item => item.revision },
            { key: 'updated', label: 'Updated', className: 'whitespace-nowrap text-xs tabular-nums', render: item => displayUtc(item.updated_at) },
            { key: 'actions', label: 'Actions', render: item => <div className="flex flex-wrap gap-1">
              {item.can_edit && info.capabilities.includes('reports.manage') && <>
                <Button size="sm" variant="outline" icon={<Pencil size={13} />} onClick={() => { setEditing(item); setGenerating(null); }}>Edit</Button>
                <Button size="sm" variant="ghost" icon={<Copy size={13} />} disabled={busy} onClick={() => void duplicate(item)}>Duplicate</Button></>}
              {item.can_generate && info.capabilities.includes('reports.generate') && <Button size="sm" variant="outline" icon={<FileText size={14} />} onClick={() => setGenerating(item)}>Generate</Button>}
            </div> },
          ]} />}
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
  const [selection, setSelected] = useState<ReportRun | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const { page, loading, error: loadError } = useReportPage<ReportRun>(reportUrl('/runs', { state, q: query.trim(), limit: '50', cursor: cursors[cursors.length - 1] }), refresh);
  const selected = page?.items.find(item => item.id === selection?.id) ?? selection;
  useEffect(() => {
    if (!page?.items.some(r => r.state === 'QUEUED' || r.state === 'GENERATING')) return;
    const timer = window.setInterval(() => setRefresh(n => n + 1), 5000);
    return () => window.clearInterval(timer);
  }, [page]);
  async function action(run: ReportRun, kind: 'cancel' | 'regenerate') {
    setBusy(true); setError('');
    try {
      const result = await reportWrite<ReportRun>('/runs/' + encodeURIComponent(run.id) + '/' + kind, {});
      setSelected(result); setNotice(kind === 'cancel' ? 'Cancellation requested.' : 'New run queued from this template revision.'); setRefresh(n => n + 1);
    } catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  async function download(run: ReportRun, format: 'pdf' | 'csv') {
    setError('');
    try { await downloadReport(run.id, format); } catch (err) { setError(reportError(err)); }
  }
  return <Card title="Generated Reports" subtitle="Inspect report state, coverage, issues and available artifacts."
    action={<Button size="sm" variant="outline" icon={<RefreshCw size={14} />} onClick={() => setRefresh(n => n + 1)}>Refresh</Button>}>
    <div className="space-y-3 text-[13px]">
      <div className="grid items-end gap-3 sm:grid-cols-[minmax(0,24rem)_12rem]"><SearchField label="Search reports" placeholder="Report name" value={query} onChange={q => { setQuery(q); setCursors([null]); }} />
        <label className="fx-field-label">State<SelectControl className="mt-1" value={state} onChange={e => { setState(e.target.value); setCursors([null]); }}>
          <option value="">All states</option>{(Object.keys(stateLabels) as ReportRun['state'][]).map(s => <option key={s} value={s}>{stateLabels[s]}</option>)}</SelectControl></label></div>
      {(error || loadError) && <InlineNotice>{error || loadError}</InlineNotice>}{notice && <InlineNotice tone="success">{notice}</InlineNotice>}
      {loading && <p className="py-2 text-[13px] text-fx-muted" role="status">Loading reports…</p>}
      {!loading && !loadError && page && !page.items.length && <p role="status" className="py-6 text-center text-fx-muted">
        {cursors.length > 1 ? 'No more reports on this page.' : query.trim() || state ? 'No generated reports match these filters.'
          : info.capabilities.includes('reports.generate')
            ? <>No reports generated yet. Choose a template in the <Link className="font-semibold underline" to="/reports/library">Report Library</Link>.</>
            : 'No generated reports are available.'}
      </p>}
      {selected && <div className="space-y-2 rounded-card border border-fx-border p-3">
        <div className="flex flex-wrap items-center justify-between gap-2"><strong className="min-w-0 [overflow-wrap:anywhere]">{selected.template_name} · Run {selected.version} · {stateLabels[selected.state]}</strong><Button size="sm" variant="ghost" onClick={() => setSelected(null)}>Close</Button></div>
        <p className="break-all text-xs text-fx-muted"><span className="font-mono">{selected.id}</span> · template revision {selected.template_revision}</p><RangeText range={selected.range} />
        {selected.coverage && <p>Valid sources · {selected.coverage.valid_sources}/{selected.coverage.required_sources}
          {' · '}Time covered · {timeCoverage(selected.coverage.time_fraction)}
          {selected.coverage.longest_gap_ms != null && ' · Longest common gap ' + selected.coverage.longest_gap_ms + ' ms'}
        </p>}
        {selected.state === 'PARTIAL' && <InlineNotice tone="warning">
          {selected.coverage && selected.coverage.valid_sources === selected.coverage.required_sources
            ? 'All listed sources contributed. Some periods or calculations are incomplete.'
            : 'Some sources, periods or calculations are incomplete.'}
          {!selected.issues.some(issue => missingWindow(issue.gap_from, issue.gap_to)) &&
            ' This run does not identify exact missing time ranges.'}
        </InlineNotice>}
        {selected.issues.map((issue, i) => {
          const gap = missingWindow(issue.gap_from, issue.gap_to);
          return <div key={i} className="break-words rounded-control bg-slate-50 px-3 py-2">
            <strong>{issue.source_label || issueLabel(issue.code)}</strong> · {issue.message}
            {gap && <p className="tabular-nums">Longest missing interval (UTC) · {gap}</p>}
            {issue.source_id && <p className="break-all text-xs text-fx-muted">Source · {issue.source_id}</p>}
          </div>;
        })}
        {selected.previous_run_id && <p className="break-all">Previous run · {selected.previous_run_id}</p>}
        {selected.artifacts.map(a => <p key={a.format} className="break-all text-xs text-fx-muted">{a.format.toUpperCase()} · {a.bytes} bytes · SHA-256 <span className="font-mono">{a.sha256}</span></p>)}
      </div>}
      {!!page?.items.length && <DataTable<ReportRun> label="Generated reports" rows={page.items} rowKey={run => run.id} minWidth={760}
          columns={[
            { key: 'title', label: 'Report', className: 'max-w-sm [overflow-wrap:anywhere]', render: run => <><strong className="font-semibold text-fx-ink">{run.template_name}</strong><p className="text-xs text-fx-muted">Run {run.version} · Template revision {run.template_revision} · {displayUtc(run.created_at)}</p></> },
            { key: 'range', label: 'Range', className: 'whitespace-nowrap text-xs tabular-nums', render: run => <RangeText range={run.range} /> },
            { key: 'state', label: 'State', render: run => <Badge variant={run.state === 'FAILED' ? 'error' : run.state === 'PARTIAL' ? 'warning' : run.state === 'COMPLETED' ? 'good' : 'neutral'}>{stateLabels[run.state]}</Badge> },
            { key: 'actions', label: 'Actions', render: run => <div className="flex flex-wrap gap-1">
            <Button size="sm" variant="outline" aria-expanded={selected?.id === run.id} onClick={() => setSelected(selected?.id === run.id ? null : run)}>Details</Button>
            {run.can_download && info.capabilities.includes('reports.download') && run.artifacts.filter(a => a.available).map(a =>
              <Button key={a.format} size="sm" variant="outline" icon={<Download size={14} />} onClick={() => void download(run, a.format)}>{a.format.toUpperCase()}</Button>)}
            {run.can_cancel && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void action(run, 'cancel')}>Cancel</Button>}
            {run.can_regenerate && info.capabilities.includes('reports.generate') && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void action(run, 'regenerate')}>Regenerate</Button>}
          </div> },
          ]} />}
      <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
    </div>
  </Card>;
}
export function ReportLibraryPage() { const { info } = useReportAccess(); return info ? <Library info={info} /> : null; }
export function ReportRunsPage() { const { info } = useReportAccess(); return info ? <Runs info={info} /> : null; }
export function ReportSchedulesPage() {
  const { info } = useReportAccess();
  if (!info) return null;
  return canOpenReportSchedules(info.capabilities) ? <ReportSchedules info={info} /> :
    <Card title="Schedules unavailable"><p>Schedule management requires additional permission.</p></Card>;
}
export function ReportsRoot() { return <Navigate to="/reports/library" replace />; }
