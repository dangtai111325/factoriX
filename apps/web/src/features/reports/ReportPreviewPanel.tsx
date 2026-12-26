import React from 'react';
import { displayUtc, displayedRange } from './reportModel';
import { RangeText } from './reportUi';
import type { Coverage, ReportBlock, ReportPreview } from './reportTypes';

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

export function ReportPreviewPanel({ preview, blocks }: { preview: ReportPreview; blocks: ReportBlock[] }) {
  return <div className="space-y-3" aria-label="Sample preview results">
    <p className="text-xs text-fx-muted">Sample preview · no report artifact created. <RangeText range={preview.range} /> · {preview.range.timezone}</p>
    {preview.blocks.map(block => {
      const range = displayedRange(block.rows);
      return <details key={block.block_id} className="space-y-2 rounded border border-fx-border p-3">
        <summary className="cursor-pointer font-semibold">{blocks.find(b => b.id === block.block_id)?.title || block.block_id} · {block.coverage.valid_sources}/{block.coverage.required_sources} sources</summary>
        <CoverageSummary coverage={block.coverage} />
        {range && <p className="text-xs">Displayed observation rows · min {range.min} · max {range.max} · {range.count} numeric samples</p>}
        {block.issues.map((issue, i) => <p key={i} className="text-xs text-amber-800">{issue.code} · {issue.source_id ? issue.source_id + ' · ' : ''}{issue.message}</p>)}
        {!block.rows.length ? <p className="text-xs text-fx-muted">No verified result for this block.</p> :
          <div className="overflow-x-auto"><table className="w-full text-left text-xs">
            <thead><tr>{['Source', 'Time (UTC)', 'Metric', 'Value', 'Unit', 'Quality'].map(h => <th key={h} className="p-2">{h}</th>)}</tr></thead>
            <tbody>{block.rows.map((row, i) => <tr key={i} className="border-t border-fx-border">
              <td className="p-2">{valueText(row.label || row.source_id)}<span className="block text-fx-muted">{valueText(row.origin_id)}</span></td>
              <td className="p-2">{displayUtc(typeof row.time === 'string' ? row.time : null)}</td>
              <td className="p-2">{valueText(row.metric)}</td><td className="p-2">{valueText(row.value)}</td>
              <td className="p-2">{valueText(row.unit)}</td><td className="p-2">{valueText(row.quality)}</td>
            </tr>)}</tbody>
          </table></div>}
      </details>;
    })}
    {preview.issues.map((issue, i) => <p key={i} className="text-xs text-amber-800">{issue.code} · {issue.message}</p>)}
  </div>;
}
