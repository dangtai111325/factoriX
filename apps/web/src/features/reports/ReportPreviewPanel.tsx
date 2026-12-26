import React from 'react';
import { coverageFields, displayUtc, displayedRange } from './reportModel';
import { DataTable } from '../../components/common/DataTable';
import { RangeText } from './reportUi';
import { qualityLabel } from '../alarms/alarmLabels';
import { blockLabels, interpolationLabels, issueLabel, methodLabels, metricLabel, modeLabels, qualityPolicyLabels, resetPolicyLabels, sourceLabels } from './reportLabels';
import type { Coverage, ReportBlock, ReportPreview, SourceEvidence, SourceKind } from './reportTypes';

function valueText(value: unknown): string {
  if (value === null || value === undefined) return 'Unknown';
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : 'Unknown';
  return typeof value === 'string' || typeof value === 'boolean' ? String(value) : 'Unavailable';
}

export function CoverageSummary({ coverage, kinds }: { coverage: Coverage; kinds: SourceKind[] }) {
  const fields = coverageFields(coverage, kinds);
  return fields.length ? <dl className="grid gap-2 text-xs sm:grid-cols-3">
    {fields.map(([label, value]) => <div key={label}><dt className="text-fx-muted">{label}</dt><dd className="font-semibold">{value}</dd></div>)}
  </dl> : null;
}

function SourceDetails({ source, role }: { source: SourceEvidence; role?: string }) {
  const { extrema } = source;
  return <details className="space-y-2 border-t border-fx-border pt-2 text-xs">
    <summary className="cursor-pointer font-semibold [overflow-wrap:anywhere]">
      {role && role + ' · '}{source.label || source.source_id} · {methodLabels[source.method]}
    </summary>
    <div className="break-all text-fx-muted">Origin <span className="font-mono text-xs">{source.origin_id}</span> · Source <span className="font-mono text-xs">{source.source_id}</span></div>
    {(source.kind === 'signal' || source.kind === 'model_field') && <p>
      Revision {valueText(source.schema_revision)} · Epoch {valueText(source.epoch)} · {source.mode ? modeLabels[source.mode] : sourceLabels[source.kind]} · {qualityPolicyLabels[source.quality_policy]}
    </p>}
    {extrema?.min != null && extrema.max != null &&
      <p>Full window · Min {extrema.min} · Max {extrema.max} {source.unit}</p>}
    {(source.kind === 'signal' || source.kind === 'model_field') && <p>
      Interpolation · {interpolationLabels[source.interpolation]} · Gap limit {source.max_gap_ms == null ? 'unknown' : source.max_gap_ms + ' ms'}
      {source.method === 'counter_delta' && ' · Reset policy ' + resetPolicyLabels[source.reset_policy]}
      {source.rollover_value != null && ' · Rollover ' + source.rollover_value}
    </p>}
    <CoverageSummary coverage={source.coverage} kinds={[source.kind]} />
  </details>;
}

export function ReportPreviewPanel({ preview, blocks }: { preview: ReportPreview; blocks: ReportBlock[] }) {
  return <div className="space-y-3" aria-label="Sample preview results">
    <p className="text-xs text-fx-muted">Sample preview · no report artifact created. <RangeText range={preview.range} /> · {preview.range.timezone}</p>
    {preview.blocks.map(block => {
      const definition = blocks.find(b => b.id === block.block_id);
      const kinds = block.sources?.length ? block.sources.map(source => source.kind)
        : definition && 'bindings' in definition ? definition.bindings.map(binding => binding.kind) : [];
      const incidents = block.rows.filter(row => row.metric === 'active_duration').length;
      const range = block.sources?.length ? null : displayedRange(block.rows);
      const ratio = block.rows.some(row => row.metric === 'ratio' && Array.isArray(row.ratio_inputs));
      const rows = block.rows.map((record, index) => ({ record, index }));
      return <details key={block.block_id} className="space-y-2 rounded border border-fx-border p-3">
        <summary className="cursor-pointer font-semibold [overflow-wrap:anywhere]">
          {definition?.title || (definition ? blockLabels[definition.kind] : block.block_id)}
          {block.coverage.required_sources > 0 && ' · ' + block.coverage.valid_sources + '/' + block.coverage.required_sources + ' sources'}
          {incidents > 0 && ' · ' + incidents + (incidents === 1 ? ' incident shown' : ' incidents shown')}
        </summary>
        <CoverageSummary coverage={block.coverage} kinds={kinds} />
        {block.sources?.map((source, index) => <SourceDetails key={source.source_id + '-' + index}
          source={source} role={ratio ? (index % 2 ? 'Denominator' : 'Numerator') + ' ' + (1 + Math.floor(index / 2)) : undefined} />)}
        {range && <p className="text-xs">Displayed observation rows · min {range.min} · max {range.max} · {range.count} numeric samples</p>}
        {block.issues.map((issue, i) => <p key={i} className="text-xs text-amber-800">{issueLabel(issue.code)} · {issue.source_id ? issue.source_id + ' · ' : ''}{issue.message}</p>)}
        {!block.rows.length ? <p className="text-xs text-fx-muted">No verified result for this block.</p> :
          <DataTable label="Report preview results" rows={rows} rowKey={row => row.index} minWidth={680} columns={[
            { key: 'source', label: 'Source', className: 'max-w-xs [overflow-wrap:anywhere]', render: ({ record: row }) => row.metric === 'ratio'
              ? 'Numerator / denominator' : <>{valueText(row.label || row.source_id)}
                <span className="block font-mono text-xs text-fx-muted">{valueText(row.origin_id)}</span></> },
            { key: 'time', label: 'Time (UTC)', className: 'whitespace-nowrap tabular-nums', render: ({ record: row }) => displayUtc(typeof row.time === 'string' ? row.time : null) },
            { key: 'metric', label: 'Metric', render: ({ record }) => metricLabel(record.metric) },
            { key: 'value', label: 'Value', render: ({ record }) => valueText(record.value) },
            { key: 'unit', label: 'Unit', render: ({ record }) => valueText(record.unit) },
            { key: 'quality', label: 'Quality', render: ({ record }) => qualityLabel(record.quality) },
          ]} />}
      </details>;
    })}
    {preview.issues.map((issue, i) => <p key={i} className="text-xs text-amber-800">{issueLabel(issue.code)} · {issue.message}</p>)}
  </div>;
}
