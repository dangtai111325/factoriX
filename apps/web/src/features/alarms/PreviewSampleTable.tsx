import React from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { DataTable } from '../../components/common/DataTable';
import { DateTimePicker, Select, TextInput } from '../../components/common/FormControls';
import { serverNowMs } from '../../lib/serverClock';
import type { RuleInput } from './ruleModel';
import { maxSamples, nextSample, numericCondition, previewFreshness, previewQualities, type SampleRow } from './previewSamples';

export function PreviewSampleTable({ rule, rows, onChange }: {
  rule: RuleInput; rows: SampleRow[]; onChange: (rows: SampleRow[]) => void;
}) {
  const update = (i: number, changes: Partial<SampleRow>) =>
    onChange(rows.map((row, index) => index === i ? { ...row, ...changes } : row));
  const add = (missing: boolean) => {
    const previous = rows[rows.length - 1];
    const next = nextSample(rule, serverNowMs(), previous);
    const sample = previous?.freshness === 'NO_DATA' ? nextSample(rule, Date.parse(next.at)) : next;
    onChange([...rows, missing ? { ...sample, value: '', quality: 'UNKNOWN', freshness: 'NO_DATA' } : sample]);
  };
  return <div className="min-w-0 space-y-2">
    <p className="text-xs text-fx-muted">
      Enter increasing local times. A blank value means no value. Delays require continuous evidence. A gap over 3 seconds restarts the timer.
    </p>
    {rows.length > 0 && <DataTable label="Alarm preview samples" minWidth={700}
      rows={rows.map((row, index) => ({ ...row, index }))} rowKey={r => r.index} columns={[
        { key: 'at', label: 'Time (local)', render: r =>
          <DateTimePicker controlSize="compact" step="0.001" aria-label={'Sample time ' + (r.index + 1)}
            value={r.at} onChange={e => update(r.index, { at: e.target.value })} /> },
        { key: 'value', label: 'Value', render: r => rule.condition === 'BOOLEAN' ?
          <Select controlSize="compact" aria-label={'Sample value ' + (r.index + 1)} value={r.value}
            onChange={e => update(r.index, { value: e.target.value })}>
            <option value="">No value</option><option value="true">True</option><option value="false">False</option>
          </Select> :
          <TextInput controlSize="compact" aria-label={'Sample value ' + (r.index + 1)}
            inputMode={numericCondition(rule.condition) ? 'decimal' : 'text'} placeholder="No value"
            className="min-w-24" value={r.value} onChange={e => update(r.index, { value: e.target.value })} /> },
        { key: 'quality', label: 'Quality', render: r =>
          <Select controlSize="compact" aria-label={'Sample quality ' + (r.index + 1)} value={r.quality}
            onChange={e => update(r.index, { quality: e.target.value as SampleRow['quality'] })}>
            {previewQualities.map(value => <option key={value}>{value}</option>)}
          </Select> },
        { key: 'freshness', label: 'Freshness', render: r =>
          <Select controlSize="compact" aria-label={'Sample freshness ' + (r.index + 1)} value={r.freshness}
            onChange={e => update(r.index, { freshness: e.target.value as SampleRow['freshness'] })}>
            {previewFreshness.map(value => <option key={value}>{value}</option>)}
          </Select> },
        { key: 'remove', label: 'Remove', render: r =>
          <Button type="button" variant="ghost" size="sm" aria-label={'Remove sample ' + (r.index + 1)}
            onClick={() => onChange(rows.filter((_, i) => i !== r.index))}><Trash2 size={15} aria-hidden="true" /></Button> },
      ]} />}
    <div className="flex flex-wrap items-center gap-2">
      <Button type="button" size="sm" variant="outline" icon={<Plus size={14} aria-hidden="true" />}
        onClick={() => add(false)} disabled={rows.length >= maxSamples}>Add sample</Button>
      <Button type="button" size="sm" variant="outline" onClick={() => add(true)}
        disabled={rows.length >= maxSamples}>Add missing signal</Button>
      <span className="text-xs text-fx-muted">{rows.length} / {maxSamples} samples</span>
    </div>
  </div>;
}
