import React from 'react';
import { displayUtc, displayedRange } from './reportModel';
import { DataTable } from '../../components/common/DataTable';
import { RangeText } from './reportUi';
import type { Coverage, ReportBlock, ReportPreview, SourceEvidence } from './reportTypes';

function valueText(value: unknown): string {
  if (value === null || value === undefined) return 'Unknown';
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : 'Unknown';
  return typeof value === 'string' || typeof value === 'boolean' ? String(value) : 'Unavailable';
}

export function CoverageSummary({ coverage }: { coverage: Coverage }) {
  const c = coverage;
  const time = c.time_fraction === null || c.time_fraction === undefined ? 'Unknown' : (100 * c.time_fraction).toFixed(1) + '%';
  return <dl className="grid gap-2 text-xs sm:grid-cols-3">
    {[
      ['Valid sources', valueText(c.valid_sources) + ' / ' + valueText(c.required_sources)],
      ['Valid samples', valueText(c.valid_samples) + ' / ' + valueText(c.expected_samples)],
      ['Time coverage', time],
      ['Longest gap', c.longest_gap_ms == null ? 'Unknown' : valueText(c.longest_gap_ms) + ' ms'],
    ].map(([label, value]) => <div key={label}><dt className="text-fx-muted">{label}</dt><dd className="font-semibold">{value}</dd></div>)}
  </dl>;
}

function SourceDetails({ source, role }: { source: SourceEvidence; role?: string }) {
  const { extrema } = source;
  return <details className="space-y-2 border-t border-fx-border pt-2 text-xs">
    <summary className="cursor-pointer font-semibold">
      {role && role + ' · '}{source.label || source.source_id} · {source.method}
    </summary>
    <div className="break-all font-mono text-fx-muted">Origin {source.origin_id} · Source {source.source_id}</div>
    <p>Revision {valueText(source.schema_revision)} · Epoch {valueText(source.epoch)} · {source.mode || source.kind} · {source.quality_policy}</p>
    {extrema?.min != null && extrema.max != null &&
      <p>Full window · Min {extrema.min} · Max {extrema.max} {source.unit}</p>}
    {(source.kind === 'signal' || source.kind === 'model_field') && <p>
      Interpolation · {source.interpolation} · Gap limit {source.max_gap_ms == null ? 'unknown' : source.max_gap_ms + ' ms'}
      {source.method === 'counter_delta' && ' · Reset policy ' + source.reset_policy}
      {source.rollover_value != null && ' · Rollover ' + source.rollover_value}
    </p>}
    <CoverageSummary coverage={source.coverage} />
  </details>;
}

export function ReportPreviewPanel({ preview, blocks }: { preview: ReportPreview; blocks: ReportBlock[] }) {
  return <div className="space-y-3" aria-label="Sample preview results">
    <p className="text-xs text-fx-muted">Sample preview · no report artifact created. <RangeText range={preview.range} /> · {preview.range.timezone}</p>
    {preview.blocks.map(block => {
      const range = block.sources?.length ? null : displayedRange(block.rows);
      const ratio = block.rows.some(row => row.metric === 'ratio' && Array.isArray(row.ratio_inputs));
      const rows = block.rows.map((record, index) => ({ record, index }));
      return <details key={block.block_id} className="space-y-2 rounded border border-fx-border p-3">
        <summary className="cursor-pointer font-semibold">{blocks.find(b => b.id === block.block_id)?.title || block.block_id} · {block.coverage.valid_sources}/{block.coverage.required_sources} sources</summary>
        <CoverageSummary coverage={block.coverage} />
        {block.sources?.map((source, index) => <SourceDetails key={source.source_id + '-' + index}
          source={source} role={ratio ? ['Numerator', 'Denominator'][index] : undefined} />)}
        {range && <p className="text-xs">Displayed observation rows · min {range.min} · max {range.max} · {range.count} numeric samples</p>}
        {block.issues.map((issue, i) => <p key={i} className="text-xs text-amber-800">{issue.code} · {issue.source_id ? issue.source_id + ' · ' : ''}{issue.message}</p>)}
        {!block.rows.length ? <p className="text-xs text-fx-muted">No verified result for this block.</p> :
          <DataTable label="Report preview samples" rows={rows} rowKey={row => row.index} minWidth={680} columns={[
            { key: 'source', label: 'Source', render: ({ record: row }) => row.metric === 'ratio'
              ? 'Numerator / denominator' : <>{valueText(row.label || row.source_id)}
                <span className="block font-mono text-xs text-fx-muted">{valueText(row.origin_id)}</span></> },
            { key: 'time', label: 'Time (UTC)', render: ({ record: row }) => displayUtc(typeof row.time === 'string' ? row.time : null) },
            ...['metric', 'value', 'unit', 'quality'].map(key => ({
              key, label: key, render: ({ record }: typeof rows[number]) => valueText(record[key]),
            })),
          ]} />}
      </details>;
    })}
    {preview.issues.map((issue, i) => <p key={i} className="text-xs text-amber-800">{issue.code} · {issue.message}</p>)}
  </div>;
}
