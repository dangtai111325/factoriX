import { useApp } from '../../store/AppContext';
import { useInstallation } from '../../features/installation';
import { resourceChoices, type ResourceOption } from '../../utils/resourceIdentity';
import { ModelResources } from './ModelResources';
import { CatalogLayoutToggle, useCatalogLayout } from '../../components/common/CatalogLayout';
// Catalog of Data Models: a grid of cards with a live mini preview, search and filters.
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Archive, AlertTriangle, Boxes, Clock, Copy, CopyPlus, EllipsisVertical, Pause, Pencil, Play, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { SearchField } from '../../components/common/SearchPicker';
import { DataTable, TablePagination, type TableColumn } from '../../components/common/DataTable';
import { formatJsonText } from './json';
import { errorText, matchingModels, MODEL_PAGE_SIZE, type ModelQuery } from './api';
import { useModelBody } from './hooks';
import type { ModelListItem } from './types';
import { Banner, IconMenu, Skeleton, StateChip, sampleLabel, timeAgo, useNow } from './ui';

export interface CardActions {
  open: (m: ModelListItem) => void;
  edit?: (m: ModelListItem) => void;
  duplicate?: (m: ModelListItem) => void;
  duplicateToMachines?: (m: ModelListItem) => void;
  toggleRunning?: (m: ModelListItem) => void;
  archive?: (m: ModelListItem) => void;
  remove?: (m: ModelListItem) => void;
}

/** Actions on several selected cards (UX#4); each one confirms with the count first. */
export interface BulkActions {
  pause?: (models: ModelListItem[]) => void;
  resume?: (models: ModelListItem[]) => void;
  remove?: (models: ModelListItem[]) => void;
  duplicateToMachines?: (models: ModelListItem[]) => void;
}

interface Props {
  selectedCache: React.MutableRefObject<Map<string, ModelListItem>>;
  query: ModelQuery;
  setQuery: React.Dispatch<React.SetStateAction<ModelQuery>>;
  pageInfo: {offset:number;total:number;matched:number;running:number;machines:string[];machineOptions?:ResourceOption[]};
  models: ModelListItem[];
  loading: boolean;
  loaded: boolean;
  error: string | null;
  onReload: () => void;
  onCreate?: () => void;
  actions: CardActions;
  bulk: BulkActions;
  /** Ids with a pause/resume request running (in-flight guard). */
  busyIds: Set<string>;
  /** Selected card ids (kept by the page so a bulk action can clear it when done). */
  selection: Set<string>;
  onSelection: (next: Set<string>) => void;
}

function useInView<T extends Element>(): [React.RefObject<T>, boolean] {
  const ref = useRef<T>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === 'undefined') {
      setVisible(true);
      return;
    }
    const io = new IntersectionObserver((entries) => setVisible(entries.some((e) => e.isIntersecting)), { rootMargin: '200px' });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  return [ref, visible];
}

const PREVIEW_LINES = 6;

const ModelCard: React.FC<{ model: ModelListItem; actions: CardActions; busy: boolean; now: number; selected: boolean; onToggle: (shift: boolean) => void }> = ({
  model,
  actions,
  busy,
  now,
  selected,
  onToggle,
}) => {
  const [ref, visible] = useInView<HTMLDivElement>();
  const running = model.state === 'RUNNING';
  const live = useModelBody(model.id, { enabled: visible && running, initial: model.latest_body, pollMs: Math.max(5000, model.sample_ms) });
  const body = live.body ?? model.latest_body;
  const sampledAt = live.sampledAt ?? model.last_sampled_at;
  const errorCount = live.errors.length || model.error_count;
  const lines = useMemo(() => {
    if (!body) return [];
    const all = formatJsonText(body, true).split('\n');
    return all.length > PREVIEW_LINES ? [...all.slice(0, PREVIEW_LINES), '  …'] : all;
  }, [body]);

  const items = [
    ...(actions.edit ? [{ key: 'edit', label: 'Edit', icon: <Pencil className="w-3.5 h-3.5" />, onSelect: () => actions.edit?.(model) }] : []),
    ...(actions.duplicate ? [{ key: 'dup', label: 'Duplicate…', icon: <Copy className="w-3.5 h-3.5" />, onSelect: () => actions.duplicate?.(model) }] : []),
    ...(actions.duplicateToMachines ? [{ key: 'dupm', label: 'Duplicate to resources…', icon: <CopyPlus className="w-3.5 h-3.5" />, onSelect: () => actions.duplicateToMachines?.(model) }] : []),
    ...(actions.toggleRunning ? [{
      key: 'run',
      label: running ? 'Pause' : 'Resume',
      icon: running ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />,
      disabled: busy,
      onSelect: () => actions.toggleRunning?.(model),
      separator: true,
    }] : []),
    ...(actions.archive && !running ? [{ key: 'archive', label: 'Archive…', disabled: busy,
      icon: <Archive size={14} />, onSelect: () => actions.archive?.(model) }] : []),
    ...(actions.remove ? [{ key: 'del', label: 'Delete…', icon: <Trash2 className="w-3.5 h-3.5" />, danger: true, onSelect: () => actions.remove?.(model), separator: true }] : []),
  ];

  return (
    <div
      ref={ref}
      role="listitem"
      className={`group relative flex min-w-0 flex-col bg-white border rounded-xl shadow-sm hover:shadow-md transition focus-within:ring-2 focus-within:ring-blue-300 ${
        selected ? 'border-blue-500 ring-1 ring-blue-300' : 'border-[#CBD5E1] hover:border-[#9FB4D1]'
      }`}
    >
      <div className="flex items-start gap-2 px-4 pt-3.5">
        {(actions.toggleRunning || actions.duplicateToMachines || actions.remove) && <input
          type="checkbox"
          checked={selected}
          onChange={() => undefined}
          onClick={(e) => onToggle(e.shiftKey)}
          aria-label={`Select ${model.name}`}
          title="Select (Shift+click selects a range)"
          className="mt-1 shrink-0"
        />}
        <button
          type="button"
          onClick={() => actions.open(model)}
          className="min-w-0 flex-1 text-left outline-none"
          aria-label={`Open ${model.name}`}
        >
          <h3 className="text-[14px] font-bold text-[#111B37] truncate group-hover:text-[#134074]" title={model.name}>
            {model.name}
          </h3>
          <p className="text-[12px] text-fx-muted truncate" title={model.description}>
            {model.description || ' '}
          </p>
        </button>
        <StateChip state={model.state} />
        {items.length > 0 && <IconMenu label={`Actions for ${model.name}`} icon={<EllipsisVertical className="w-4 h-4" />} items={items} />}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 mt-2 text-[12px] text-[#334568]">
        <span className="inline-flex items-center gap-1" title="Sampling rate">
          <Clock className="w-3 h-3 text-slate-400" /> every {sampleLabel(model.sample_ms)}
        </span>
        <span>{model.field_count} field{model.field_count === 1 ? '' : 's'}</span>
        {errorCount > 0 && (
          <span className="inline-flex items-center gap-1 text-red-700 font-semibold">
            <AlertTriangle className="w-3 h-3" /> {errorCount} error{errorCount === 1 ? '' : 's'}
          </span>
        )}
      </div>
      <div className="px-4 mt-1.5 flex flex-wrap gap-1 min-h-[20px]">
        {model.machines.slice(0, 4).map((m) => (
          <span key={m} className="text-[12px] font-semibold [overflow-wrap:anywhere] px-1.5 py-0.5 rounded bg-[#EEF5FF] text-[#1D4ED8] border border-[#D2E3FA]">
            {m}
          </span>
        ))}
        {model.machines.length > 4 && <span className="text-[12px] text-fx-muted">+{model.machines.length - 4}</span>}
      </div>
      <button
        type="button"
        tabIndex={-1}
        onClick={() => actions.open(model)}
        aria-hidden="true"
        className="mx-4 mt-2.5 mb-2 text-left rounded-lg bg-[#F8FAFC] border border-[#E2E8F0] px-3 py-2 h-[130px] overflow-hidden"
      >
        {live.loading && !body ? (
          <div className="space-y-1.5">
            <Skeleton className="h-2.5 w-1/3" />
            <Skeleton className="h-2.5 w-2/3" />
            <Skeleton className="h-2.5 w-1/2" />
          </div>
        ) : lines.length ? (
          <pre className={`font-mono text-[12px] leading-4 whitespace-pre overflow-hidden ${running ? 'text-fx-body' : 'text-fx-muted'}`}>{lines.join('\n')}</pre>
        ) : (
          <span className="text-[12px] text-fx-muted">{running ? 'Waiting for the first sample…' : 'Paused — no body is produced.'}</span>
        )}
      </button>
      <div className="flex items-center justify-between px-4 pb-3 text-[12px] text-fx-muted">
        <span>Last sample {timeAgo(sampledAt, now)}</span>
        {running && visible && live.stream === 'open' && <span className="inline-flex items-center gap-1 text-emerald-700"><span className="w-1.5 h-1.5 rounded-full bg-[#0DBA67] animate-pulse" /> live</span>}
      </div>
    </div>
  );
};


function ModelTable({ models, actions, busyIds, selection, onToggle }: {
  models: ModelListItem[]; actions: CardActions; busyIds: Set<string>; selection: Set<string>; onToggle: (id: string, shift: boolean) => void;
}) {
  const columns: TableColumn<ModelListItem>[] = [
    ...(actions.toggleRunning || actions.duplicateToMachines || actions.remove ? [{ key: 'select', label: 'Select', render: (model: ModelListItem) => <input type="checkbox" aria-label={'Select ' + model.name}
      checked={selection.has(model.id)} onChange={() => undefined} onClick={e => onToggle(model.id, e.shiftKey)} /> }] : []),
    { key: 'name', label: 'Model', render: model => <div className="min-w-[180px] max-w-md [overflow-wrap:anywhere]">
      <button type="button" className="text-left font-bold text-[#134074] hover:underline" onClick={() => actions.open(model)}>{model.name}</button>
      {model.description && <p className="line-clamp-2 text-[#657794]" title={model.description}>{model.description}</p>}
    </div> },
    { key: 'state', label: 'State', render: model => <StateChip state={model.state} /> },
    { key: 'resources', label: 'Resources', render: model => <ModelResources key={model.id} names={model.machines} /> },
    { key: 'fields', label: 'Fields', render: model => model.field_count },
    { key: 'sample', label: 'Sampling', render: model => sampleLabel(model.sample_ms) },
    { key: 'actions', label: 'Actions', render: model => {
      const running = model.state === 'RUNNING';
      return <div className="flex flex-wrap gap-1 min-w-[170px]">
        {actions.edit && <Button size="sm" variant="ghost" onClick={() => actions.edit?.(model)}>Edit</Button>}
        {actions.duplicate && <Button size="sm" variant="ghost" onClick={() => actions.duplicate?.(model)}>Duplicate</Button>}
        {actions.duplicateToMachines && <Button size="sm" variant="ghost" onClick={() => actions.duplicateToMachines?.(model)}>Resources</Button>}
        {actions.toggleRunning && <Button size="sm" variant="outline" disabled={busyIds.has(model.id)} onClick={() => actions.toggleRunning?.(model)}>{running ? 'Pause' : 'Resume'}</Button>}
        {actions.archive && !running && <Button size="sm" variant="outline" disabled={busyIds.has(model.id)}
          onClick={() => actions.archive?.(model)}>Archive…</Button>}
        {actions.remove && <Button size="sm" variant="danger" onClick={() => actions.remove?.(model)}>Delete</Button>}
      </div>;
    } },
  ];
  return <DataTable label="Data models" rows={models} columns={columns} rowKey={model => model.id} minWidth={650} />;
}

const selectCls = 'fx-input w-auto min-w-0 max-w-full';

function ResourceFilter({ page, value, onChange }: { page: Props['pageInfo']; value: string; onChange: (value: string) => void }) {
  const { resources } = useApp();
  const { profile } = useInstallation();
  const options = useMemo(() => page.machineOptions
    ? resourceChoices(page.machineOptions, resources, profile?.display_name || 'Local')
    : page.machines.map(name => ({ id: name, label: name })), [page, resources, profile?.display_name]);
  const active = value && options.find(option => option.id === value);
  return <select value={value} onChange={e => onChange(e.target.value)} className={selectCls + ' sm:!max-w-sm'}
    aria-label="Filter by resource" title={active ? active.label : undefined}>
    <option value="">All resources</option>
    {value && !active && <option value={value}>Resource unavailable · {value}</option>}
    {options.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
  </select>;
}

export const ModelCatalog: React.FC<Props> = ({ models, query, setQuery, pageInfo, selectedCache, loading, loaded, error, onReload, onCreate, actions, bulk, busyIds, selection, onSelection }) => {
  const { q, machine, state } = query;
  const setQ = (q: string) => setQuery(prev => ({ ...prev, q, page: 0 }));
  const setMachine = (machine: string) => setQuery(prev => ({ ...prev, machine, page: 0 }));
  const setState = (state: string) => setQuery(prev => ({ ...prev, state, page: 0 }));
  const setPage = (page: number) => setQuery(prev => ({ ...prev, page }));
  const view = useCatalogLayout('models');
  const [selecting, setSelecting] = useState(false);
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const bulkRequest = useRef<AbortController | null>(null);
  useEffect(() => {
    for (const id of selectedCache.current.keys()) if (!selection.has(id)) selectedCache.current.delete(id);
    for (const row of models) if (selection.has(row.id)) selectedCache.current.set(row.id, row);
  }, [models, selection, selectedCache]);
  useEffect(() => {
    setSelecting(false); setSelectionError(null);
    return () => bulkRequest.current?.abort();
  }, [query]);
  const now = useNow(5000);
  const anchor = useRef<string | null>(null);
  const filtered = models, visibleModels = models;
  const currentPage = Math.floor(pageInfo.offset / MODEL_PAGE_SIZE);
  const pageCount = Math.max(1, Math.ceil(pageInfo.matched / MODEL_PAGE_SIZE));
  const filtersActive = Boolean(q || machine || state);
  const runningShown = pageInfo.running;
  const cached = new Map([...selectedCache.current, ...models.map(row => [row.id,row] as const)]);
  const selectedModels = [...selection].flatMap(id => cached.get(id) || []);
  const hiddenSelected = selectedModels.filter(m => !models.some(row => row.id === m.id)).length;
  const selectMatching = async () => {
    const ctrl = new AbortController();
    bulkRequest.current?.abort(); bulkRequest.current = ctrl;
    setSelecting(true); setSelectionError(null);
    try {
      const rows = await matchingModels(query, ctrl.signal);
      if (ctrl.signal.aborted) return;
      const next = new Set(selection);
      const remove = rows.every(row => next.has(row.id));
      for (const row of rows) {
        if (remove) next.delete(row.id);
        else { next.add(row.id); selectedCache.current.set(row.id, row); }
      }
      onSelection(next);
    } catch (err) {
      if (!ctrl.signal.aborted) setSelectionError(errorText(err, 'Could not select matching models.'));
    } finally {
      if (!ctrl.signal.aborted) setSelecting(false);
    }
  };

  const toggle = (id: string, shift: boolean) => {
    const next = new Set(selection);
    const from = anchor.current ? filtered.findIndex((m) => m.id === anchor.current) : -1;
    const to = filtered.findIndex((m) => m.id === id);
    if (shift && from >= 0 && to >= 0) {
      filtered.slice(Math.min(from, to), Math.max(from, to) + 1).forEach((m) => next.add(m.id));
    } else if (next.has(id)) next.delete(id);
    else next.add(id);
    anchor.current = id;
    onSelection(next);
  };
  const emptyCatalog = loaded && pageInfo.total === 0 && !filtersActive && !error;
  const canSelect = Boolean(bulk.pause || bulk.resume || bulk.duplicateToMachines || bulk.remove);
  const allShownSelected = selection.size >= pageInfo.matched && filtered.length > 0 && filtered.every((m) => selection.has(m.id));

  return (
    <div className="space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-[20px] font-bold text-[#111B37]">Data Models</h1>
        </div>
        {onCreate && !emptyCatalog && <Button variant="primary" size="lg" onClick={onCreate} icon={<Plus className="w-4 h-4" />}>
          Create model
        </Button>}
      </div>

      {(error || selectionError) && (
        <Banner tone="error" action={<Button size="sm" variant="outline" onClick={onReload}>Retry</Button>}>
          {error || selectionError}
        </Banner>
      )}

      {(pageInfo.total > 0 || filtersActive) && (
        <div className="flex flex-wrap items-center gap-2 bg-white border border-[#CBD5E1] rounded-xl p-2.5">
          <div className="min-w-0 basis-full sm:flex-1 sm:min-w-[180px]">
            <SearchField label="Search data models" placeholder="Model, description or device code"
              value={q} onChange={value => { setQ(value); setPage(0); }} />
          </div>
          <ResourceFilter page={pageInfo} value={machine} onChange={setMachine} />
          <select value={state} onChange={(e) => { setState(e.target.value); setPage(0); }} className={selectCls} aria-label="Filter by state">
            <option value="">All states</option>
            <option value="RUNNING">Running</option>
            <option value="PAUSED">Paused</option>
          </select>
          {filtersActive && (
            <Button size="sm" variant="ghost" onClick={() => { setQ(''); setMachine(''); setState(''); setPage(0); }}>
              Clear
            </Button>
          )}
          <span className="ml-auto text-[12px] text-fx-muted" aria-live="polite">
            {filtersActive ? `${pageInfo.matched} of ${pageInfo.total}` : pageInfo.total} model{pageInfo.total === 1 ? '' : 's'} · {runningShown} running
          </span>
          <CatalogLayoutToggle label="Model view" {...view} />
          <button type="button" onClick={onReload} disabled={loading} aria-label="Reload" title="Reload" className="p-1.5 rounded text-slate-500 hover:bg-slate-100 disabled:opacity-50">
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      )}

      {canSelect && filtered.length > 0 && (
        <div
          role="toolbar"
          aria-label="Selection"
          className={`flex flex-wrap items-center gap-2 rounded-xl px-3 py-2 text-[12px] ${selection.size ? 'bg-blue-50/70 border border-blue-100' : ''}`}
        >
          <label className="inline-flex items-center gap-2 font-semibold text-[#334568] cursor-pointer">
            <input
              type="checkbox"
              checked={allShownSelected}
              disabled={selecting}
              onChange={() => void selectMatching()}
              aria-label="Select all matching models"
            />
            {selection.size ? `${selection.size} selected` : 'Select'}
            {hiddenSelected > 0 && <span className="font-normal text-[#657794]">({hiddenSelected} off this page)</span>}
          </label>
          {selection.size > 0 && (
            <>
              {bulk.pause && <Button size="sm" variant="outline" icon={<Pause className="w-3.5 h-3.5" />} onClick={() => bulk.pause?.(selectedModels)}>
                Pause
              </Button>}
              {bulk.resume && <Button size="sm" variant="outline" icon={<Play className="w-3.5 h-3.5" />} onClick={() => bulk.resume?.(selectedModels)}>
                Resume
              </Button>}
              {bulk.duplicateToMachines && <Button size="sm" variant="outline" icon={<CopyPlus className="w-3.5 h-3.5" />} onClick={() => bulk.duplicateToMachines?.(selectedModels)}>
                Duplicate to resources…
              </Button>}
              {bulk.remove && <Button size="sm" variant="danger" icon={<Trash2 className="w-3.5 h-3.5" />} onClick={() => bulk.remove?.(selectedModels)}>
                Delete…
              </Button>}
              <Button size="sm" variant="ghost" onClick={() => onSelection(new Set())}>
                Clear
              </Button>
            </>
          )}
        </div>
      )}

      {!loaded && loading ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 2xl:grid-cols-3 gap-4" aria-busy="true" aria-label="Loading data models">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="bg-white border border-[#E2E8F0] rounded-xl p-4 space-y-3">
              <Skeleton className="h-4 w-1/2" />
              <Skeleton className="h-3 w-1/3" />
              <Skeleton className="h-24 w-full" />
            </div>
          ))}
        </div>
      ) : emptyCatalog ? (
        <EmptyState onCreate={onCreate} />
      ) : error && !filtered.length ? null : filtered.length === 0 ? (
        <div role="status" className="rounded-xl border border-dashed border-[#CBD5E1] bg-white p-5 text-[13px] text-slate-600">
          No models match these filters. Change your search or clear the filters to see all models.
        </div>
      ) : (
        <div className="rounded-xl border border-[#CBD5E1] bg-white">
          {view.layout === 'list' ? <ModelTable models={visibleModels} actions={actions} busyIds={busyIds}
            selection={selection} onToggle={toggle} /> :
            <div role="list" aria-label="Data models" className="grid grid-cols-1 gap-4 lg:grid-cols-2 2xl:grid-cols-3 p-3">
              {visibleModels.map((m) => <ModelCard key={m.id} model={m} actions={actions} busy={busyIds.has(m.id)}
                now={now} selected={selection.has(m.id)} onToggle={(shift) => toggle(m.id, shift)} />)}
            </div>}
          {pageCount > 1 && <TablePagination page={currentPage} count={pageCount} onPage={setPage} />}
        </div>
      )}
    </div>
  );
};

export const EmptyState: React.FC<Pick<Props, 'onCreate'>> = ({ onCreate }) => (
  <section aria-labelledby="model-start" className="rounded-xl border border-[#CBD5E1] bg-white p-4 text-left sm:p-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="flex items-center gap-3">
        <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[#EEF5FF] text-[#134074]">
          <Boxes aria-hidden="true" className="h-5 w-5" />
        </span>
        <h2 id="model-start" className="text-[18px] font-bold text-[#111B37]">No data models yet</h2>
      </div>
      {onCreate && (
        <Button variant="primary" onClick={onCreate} icon={<Plus className="h-4 w-4" />}>Create model</Button>
      )}
    </div>
    <p className="mt-3 max-w-prose text-sm text-[#334568]">
      A model combines signals and calculations into a record you can reuse in dashboards, reports and integrations.
    </p>
    {onCreate ? (
      <ol className="mt-4 grid gap-4 border-t border-slate-100 pt-4 text-[13px] leading-relaxed text-[#334568] lg:grid-cols-3 lg:gap-6">
        <li><strong className="mb-1 block text-[#111B37]">1. Basics</strong>Name the model and choose how often to read its inputs.</li>
        <li><strong className="mb-1 block text-[#111B37]">2. Body</strong>Choose signals from your resources. Add calculations if needed.</li>
        <li><strong className="mb-1 block text-[#111B37]">3. Review</strong>Check the values and any missing inputs. Save paused to verify before you start.</li>
      </ol>
    ) : (
      <p className="mt-3 text-sm text-[#334568]">Ask a model editor to create the first model.</p>
    )}
  </section>
);
