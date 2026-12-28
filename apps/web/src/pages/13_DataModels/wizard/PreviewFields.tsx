import React from 'react';
import { resourceLabel, resourcePath, type CatalogIndex } from '../rules';
import type { PreviewField } from '../types';
import { modelSearchTerm } from './modelSearch';

export function needsReview(field: PreviewField) {
  return field.value == null || Boolean(field.error || field.typeIssue) || field.quality !== 'good';
}

function valueLabel(field: PreviewField) {
  if (field.error || field.value == null) return 'No value';
  if (field.literal != null) return field.literal;
  if (typeof field.value === 'string') return field.value || 'Empty text';
  return JSON.stringify(field.value);
}

function reviewHint(field: PreviewField) {
  if (field.error || field.typeIssue) return field.error || field.typeIssue;
  if (field.qualityReason) return field.qualityReason;
  if (!field.quality) return 'Quality unavailable. Check the source before exporting.';
  if (field.quality !== 'good') return 'Check the source connection and latest reading.';
  return field.computed ? 'This rule returned null. Check the inputs and any fallback.' : 'Check the input signal and its latest reading.';
}

function fieldDetails(field: PreviewField, index?: CatalogIndex | null) {
  const signal = field.signalId && index?.sigById.get(field.signalId);
  const source = signal && index
    ? [...resourcePath(index, signal.resourceId).map(resourceLabel), signal.key].filter(Boolean).join(' › ')
    : field.computed ? 'Calculated' : field.signalId ? 'Source not in catalog' : '';
  const input = signal && [signal.dataType, signal.unit].filter(Boolean).join(' ');
  const metadata = [
    input && `Input ${input}`,
    field.declared && `Output ${field.declared}`,
    field.observed && `JSON ${field.observed}`,
    field.roundDigits != null && `Round ${field.roundDigits}`,
    field.quality && !(field.quality === 'good' && needsReview(field)) &&
      `${field.declared ? 'Input quality' : 'Quality'} ${field.quality.replace(/_/g, ' ')}`,
  ].filter(Boolean).join(' · ');
  const warning = field.wideInteger ? 'Large integer. Use a lossless parser or export this counter as a string.'
    : field.declared === 'int' && signal && /^float/.test(signal.dataType)
    ? 'Integer conversion discards the fractional part.' : null;
  const search = [field.path, source, metadata, signal && signal.name, field.error, field.typeIssue, warning].filter(Boolean);
  return { field, source, metadata, warning, search: modelSearchTerm(search.join(' | ')) };
}

export function PreviewFields({ fields, onJump, index }: {
  fields: PreviewField[];
  onJump: (path: string, nodeId?: string) => void;
  index?: CatalogIndex | null;
}) {
  const [issuesOnly, setIssuesOnly] = React.useState(false);
  const [query, setQuery] = React.useState('');
  const term = modelSearchTerm(query);
  const rows = React.useMemo(() => fields.map(field => fieldDetails(field, index)), [fields, index]);
  const affected = rows.filter(r => needsReview(r.field) || r.warning);
  const visible = (issuesOnly ? affected : rows).filter(r => !term || r.search.includes(term));
  return (
    <div>
      <input type="search" value={query} onChange={e => setQuery(e.target.value)}
        className="w-full min-w-0 mb-2 rounded-md border border-[#CBD5E1] px-2 py-1.5 text-xs text-[#111B37]"
        aria-label="Search output fields" placeholder="Path, signal, type or unit" />
      <label className="flex items-center gap-2 text-xs text-[#334568] mb-2">
        <input type="checkbox" checked={issuesOnly} onChange={e => setIssuesOnly(e.target.checked)} />
        Show only fields to review ({affected.length} of {fields.length})
      </label>
      <p className="mb-1 text-[11px] text-slate-600">
        {term && `${visible.length} matched. `}Select a field to edit it.
      </p>
      <ul aria-label="Preview fields" className="divide-y divide-[#E2E8F0]">
        {visible.map(({ field, source, metadata, warning }, i) => (
          <li key={field.nodeId ?? field.path ?? i}>
            <button type="button" onClick={() => onJump(field.path, field.nodeId)}
              className="w-full py-2 text-left text-xs hover:bg-[#EEF5FF] focus-visible:outline-blue-600">
              <span className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] items-start gap-2">
                <span className="break-all text-[#134074] font-mono">{field.path || 'Output'}</span>
                <span className="break-all font-semibold text-[#111B37] text-right">{valueLabel(field)}</span>
              </span>
              {source && <span className="block mt-1 text-[#334568] break-words">{source}</span>}
              {metadata && <span className="block mt-1 text-[11px] text-slate-600 break-words">{metadata}</span>}
              {needsReview(field) && <span className="block pt-1 text-amber-900 break-words">{reviewHint(field)}</span>}
              {warning && <span className="block pt-1 text-amber-900 break-words">{warning}</span>}
            </button>
          </li>
        ))}
      </ul>
      {!visible.length && <p role="status" className="text-xs text-slate-600">
        {term ? 'No matching output. Try the signal key or clear the search.' : 'No fields currently need review.'}
      </p>}
    </div>
  );
}
