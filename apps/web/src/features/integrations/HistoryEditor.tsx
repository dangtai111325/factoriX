import { TextArea as TextAreaControl } from '../../components/common/FormControls';
import { TextInput as InputControl } from '../../components/common/FormControls';
import React from 'react';
import { type HistoryMode, utcInputNow } from './explorerHistory';
import { type Point } from './explorerApi';

export type HistoryDraft = { from: string; to: string; series: string; limit: string };

export function historyDraft(point?: Point, mode?: HistoryMode): HistoryDraft {
  return {
    from: utcInputNow(-3600_000), to: utcInputNow(), limit: '100',
    series: JSON.stringify(point && mode ? [{ point_id: point.id, mode }] : [], null, 2),
  };
}

export function HistoryEditor({ value, onChange }: { value: HistoryDraft; onChange: (value: HistoryDraft) => void }) {
  return (
    <fieldset className="space-y-3 rounded-lg border border-[#E3EAF3] p-3">
      <legend className="px-1 text-[13px] font-semibold text-[#334568]">History request</legend>
      <p className="text-[12px] text-[#657794]">Enter both times in UTC. The end is exclusive.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        {(['from', 'to'] as const).map(field => (
          <label key={field} className="block text-[12px] font-semibold text-fx-body">{field === 'from' ? 'From (UTC)' : 'To (UTC)'}
            <InputControl type="datetime-local" className="mt-1 w-full" value={value[field]}
              onChange={e => onChange({ ...value, [field]: e.target.value })} />
          </label>
        ))}
      </div>
      <label className="block text-[12px] font-semibold text-fx-body">Series JSON
        <TextAreaControl className="mt-1 min-h-28 w-full" value={value.series}
          onChange={e => onChange({ ...value, series: e.target.value })} />
      </label>
      <p className="text-[12px] text-[#657794]">Use point IDs from the scoped browser and a mode advertised by the source. Model fields may support snapshots within the current revision. A cursor belongs to its original query.</p>
      <label className="block text-[12px] font-semibold text-fx-body">Limit per series
        <InputControl type="number" min={1} max={1000} className="mt-1 w-28" value={value.limit}
          onChange={e => onChange({ ...value, limit: e.target.value })} />
      </label>
    </fieldset>
  );
}
