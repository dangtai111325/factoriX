/**
 * Import a dashboard exported as JSON (`POST /dashboards/import`). The file is read locally, checked
 * for the export format and optionally remapped after review. The server returns draft warnings for
 * bindings that do not resolve in this tenant (they stay, and block publishing until fixed).
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { FileJson, TriangleAlert, Upload } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Dialog } from '../13_DataModels/ui';
import { ValidationSummary } from './studio/ValidationSummary';
import { importContents, importWarnings, mappedDraft, parsePortable, proposals, type PortableDashboard } from '../../features/dashboard/portableDashboard';
import { errorLine, getSourceCatalog, importDashboard } from '../../features/dashboard/api';
import type { DashboardImportResult, SourceCatalog } from '../../features/dashboard/types';

const MAX_FILE_BYTES = 2 * 1024 * 1024;
const MAX_DOCUMENT_BYTES = 1_500_000;

export const ImportDashboardDialog: React.FC<{
  open: boolean;
  onClose: () => void;
  onImported: (d: DashboardImportResult) => void;
  onOpen: (id: string) => void;
}> = ({ open, onClose, onImported, onOpen }) => {
  const inputRef = useRef<HTMLInputElement>(null);
  const currentRead = useRef(0);
  const [portable, setPortable] = useState<PortableDashboard | null>(null);
  const [catalog, setCatalog] = useState<SourceCatalog | null>(null);
  const [origin, setOrigin] = useState('');
  const [approved, setApproved] = useState(false);
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const matches = useMemo(() => portable && catalog && origin ? proposals(portable, catalog, origin, { from, to }) : [],
    [portable, catalog, origin, from, to]);
  const peers = useMemo(() => {
    const sites = new Map<string, string>();
    for (const item of [...(catalog?.resources || []), ...(catalog?.items || [])]) {
      if (item.origin_installation_id) sites.set(item.origin_installation_id, item.origin_label || item.origin_installation_id);
    }
    return Array.from(sites);
  }, [catalog]);
  useEffect(() => {
    if (!open || !portable) return;
    const controller = new AbortController();
    getSourceCatalog(undefined, controller.signal).then((data) => {
      if (!controller.signal.aborted) setCatalog(data);
    }).catch((e) => {
      if (!controller.signal.aborted) setError(errorLine(e, 'Could not load authorized sources.'));
    });
    return () => controller.abort();
  }, [open, portable]);
  const [fileName, setFileName] = useState('');
  const [payload, setPayload] = useState<unknown>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [parseError, setParseError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<DashboardImportResult | null>(null);

  useEffect(() => {
    currentRead.current++;
    setPortable(null);
    setCatalog(null);
    if (!open) return;
    setFileName('');
    setPayload(null);
    setSummary(null);
    setName('');
    setParseError(null);
    setError(null);
    setResult(null);
  }, [open]);

  const onFile = (file: File | undefined) => {
    if (busy) return;
    const readId = ++currentRead.current;
    setError(null);
    setCatalog(null);
    setOrigin('');
    setFrom('');
    setTo('');
    setApproved(false);
    setPortable(null);
    setParseError(null);
    setPayload(null);
    setSummary(null);
    setResult(null);
    if (!file) return;
    setFileName(file.name);
    if (file.size > MAX_FILE_BYTES) {
      setParseError('The file is larger than 2 MB; a dashboard export is much smaller.');
      return;
    }
    const reader = new FileReader();
    reader.onerror = () => {
      if (readId === currentRead.current) setParseError('Unable to read the selected file.');
    };
    reader.onload = () => {
      if (readId !== currentRead.current) return;
      try {
        let data = JSON.parse(String(reader.result || '')) as Record<string, unknown>;
        if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('not an object');
        let bundle: PortableDashboard | null = null;
        if (data.format === 'factorix.dashboard.roles') {
          bundle = parsePortable(data);
          data = { ...bundle.dashboard };
        }
        const doc = (data.document || {}) as { widgets?: unknown[]; objects?: unknown[] };
        if (data.format && data.format !== 'factorix.dashboard') {
          setParseError(`This file is a “${String(data.format)}” export, not a FactoriX dashboard.`);
          return;
        }
        // The server only imports full exports (format + format_version + document); a bare document
        // used to pass this check and then fail with IMPORT_FORMAT.
        if (data.format !== 'factorix.dashboard' || !data.document) {
          setParseError('This file is not a FactoriX dashboard export. Use “Export JSON” of a dashboard to create one.');
          return;
        }
        if (!Array.isArray(doc.widgets)) {
          setParseError('This file does not contain a dashboard document (no widget list).');
          return;
        }
        const compactDocBytes = new Blob([JSON.stringify(data.document)]).size;
        if (compactDocBytes > MAX_DOCUMENT_BYTES) {
          setParseError(`The dashboard document is ${(compactDocBytes / 1_000_000).toFixed(2)} MB (limit is 1.50 MB). Remove embedded images or widgets before importing.`);
          return;
        }
        setPortable(bundle);
        setPayload(data);
        const n = typeof data.name === 'string' ? data.name : file.name.replace(/\.json$/i, '').replace(/\.dashboard$/i, '');
        setSummary(importContents({ widgets: doc.widgets, objects: doc.objects }));
        setName(n);
      } catch {
        setParseError('The file is not valid JSON.');
      }
    };
    reader.onerror = () => setParseError('The file could not be read.');
    reader.readAsText(file);
  };

  const submit = async () => {
    if (!payload || busy) return;
    setBusy(true);
    setError(null);
    try {
      let reviewed = payload;
      if (portable) {
        if (!approved || !origin || !catalog) return;
        const fresh = await getSourceCatalog();
        const next = proposals(portable, fresh, origin, { from, to });
        if (next.some((row, i) => row.status !== matches[i]?.status ||
            row.reason !== matches[i]?.reason || row.item?.token !== matches[i]?.item?.token)) {
          setApproved(false);
          setCatalog(fresh);
          setError('Source access or matching changed. Review the updated list before importing.');
          return;
        }
        reviewed = mappedDraft(portable, next);
      }
      const res = await importDashboard({ name: name.trim() || undefined, payload: reviewed });
      setResult(res);
      onImported(res);
    } catch (e) {
      setError(errorLine(e, 'The import was refused.'));
    } finally {
      setBusy(false);
    }
  };

  const warnings = useMemo(() => result ? importWarnings(result, matches) : [], [result, matches]);

  return (
    <Dialog
      open={open}
      onClose={onClose}
      busy={busy}
      title="Import dashboard"
      subtitle="Choose a JSON file exported from FactoriX. It becomes a new draft."
      width="md"
      footer={
        result ? (
          <>
            <Button variant="outline" onClick={onClose}>
              Close
            </Button>
            <Button variant="primary" onClick={() => onOpen(result.id)}>
              Open in Studio
            </Button>
          </>
        ) : (
          <>
            <Button variant="outline" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" icon={<Upload className="w-4 h-4" />} onClick={() => void submit()} loading={busy} disabled={!payload || Boolean(portable && (!origin || !approved || !catalog))}>
              Import
            </Button>
          </>
        )
      }
    >
      {result ? (
        <div className="space-y-3">
          <p className="text-[13px] text-[#334568]">
            Imported <strong className="text-[#111B37]">{result.name}</strong> as a draft.
          </p>
          {warnings.length > 0 ? (
            <div className="rounded-lg border border-amber-200 bg-amber-50 p-3">
              <p className="text-[12px] font-semibold text-amber-900 flex items-center gap-1.5">
                <TriangleAlert className="w-4 h-4" aria-hidden="true" /> {warnings.length} {warnings.length === 1 ? 'issue' : 'issues'} to review before publishing
              </p>
              <ul className="mt-1.5 text-[12px] text-amber-900 list-disc pl-5 space-y-0.5 max-h-48 overflow-y-auto">
                {warnings.map(({ message, count }) => (
                  <li key={message} className="break-words">
                    {message}{count > 1 && <strong> ×{count}</strong>}
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <ValidationSummary doc={result.document} imported />
          )}
        </div>
      ) : (
        <div className="space-y-3">
          <input ref={inputRef} type="file" accept="application/json,.json" className="sr-only" onChange={(e) => onFile(e.target.files?.[0])} aria-label="Dashboard JSON file" />
          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            className="w-full rounded-xl border-2 border-dashed border-[#CBD5E1] hover:border-[#2A82E7] bg-[#F9FAFD] p-6 text-center focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-300"
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              onFile(e.dataTransfer.files?.[0]);
            }}
          >
            <FileJson className="w-7 h-7 mx-auto text-[#657794]" aria-hidden="true" />
            <span className="block mt-2 text-[13px] font-semibold text-[#111B37]">{fileName || 'Choose a file or drop it here'}</span>
            <span className="block text-[11px] text-[#657794]">.json, up to 2 MB</span>
          </button>
          {parseError && (
            <p role="alert" className="text-[12px] text-red-700">
              {parseError}
            </p>
          )}
          {portable && (
            <section className="space-y-2 text-xs text-[#334568]">
              <label className="block font-semibold" htmlFor="site-target">Match relative sources at</label>
              <select id="site-target" className="fx-input" disabled={busy || !catalog} value={origin}
                onChange={(e) => { setOrigin(e.target.value); setApproved(false); setFrom(''); setTo(''); }}>
                <option value="">Choose a destination</option>
                <option value="local">This installation</option>
                {peers.map(([id, label]) => <option key={id} value={id}>{label} · {id.slice(0, 8)}</option>)}
              </select>
              {origin && catalog && <>
                <fieldset className="grid grid-cols-2 gap-2 rounded-lg border p-2" disabled={busy}>
                  <legend className="px-1 font-semibold">Signal prefix (optional)</legend>
                  <label>Replace prefix
                    <input className="fx-input" value={from} maxLength={80} placeholder="Prefix or comma list"
                      onChange={(e) => { setFrom(e.target.value); setApproved(false); }} />
                  </label>
                  <label>With prefix
                    <input className="fx-input" value={to} maxLength={80} placeholder="Leave blank to remove"
                      onChange={(e) => { setTo(e.target.value); setApproved(false); }} />
                  </label>
                  <p className="col-span-2 text-[#465977]">
                    {!from && to ? 'This prepends the new prefix to every signal key.' :
                      'Separate prefixes with commas. The longest matching prefix is replaced once.'}
                  </p>
                </fieldset>
                <p>{matches.filter((m) => m.item).length} of {matches.length} relative sources matched.
                  {' '}{portable.fixed} existing variables or unbound roles retained. Variable defaults cleared.</p>
                <ul className="max-h-48 overflow-auto divide-y border rounded-lg">
                  {matches.map(({ role, targetKey, status, item, reason }) => (
                    <li key={role.id} className="p-2 break-words">
                      <span className={item ? 'font-semibold text-emerald-800' : 'font-semibold text-amber-800'}>{status}</span>
                      {' · '}{[role.asset, role.key, role.field, role.type, role.unit].filter(Boolean).join(' / ')}
                      {reason && <div className="text-amber-900">{reason}</div>}
                      {targetKey !== role.key && <div className="font-mono">→ {targetKey || 'Empty key'}</div>}
                      {item && <div className="truncate" title={item.token}>
                        {item.origin_label || item.provenance?.origin_label || (origin === 'local' ? 'Local' : origin.slice(0, 8))} · {item.label}
                      </div>}
                    </li>
                  ))}
                </ul>
                <p>Ambiguous or unresolved inputs stay unbound. Check fixed dashboard links and labels in Studio.</p>
                <label className="flex gap-2 items-center">
                  <input type="checkbox" checked={approved} disabled={busy} onChange={(e) => setApproved(e.target.checked)} />
                  Create a new draft with the reviewed matches
                </label>
              </>}
            </section>
          )}
          {summary && (
            <div>
              <p className="text-[12px] text-[#334568] mb-2">
                {summary} found.
              </p>
              <label htmlFor="dash-import-name" className="block text-[12px] font-semibold text-[#334568] mb-1">
                Name
              </label>
              <input id="dash-import-name" className="fx-input" value={name} maxLength={160} onChange={(e) => setName(e.target.value)} />
            </div>
          )}
          {error && (
            <p role="alert" className="text-[12px] text-red-700 bg-red-50 border border-red-200 rounded-md px-2.5 py-1.5">
              {error}
            </p>
          )}
        </div>
      )}
    </Dialog>
  );
};
