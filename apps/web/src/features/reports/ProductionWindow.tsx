import React from 'react';
import { localStamp } from './shiftPeriods';
import { displayUtc } from './reportModel';
import type { TimeRange } from './reportTypes';

export function ProductionWindow({ name, range }: { name: string; range: TimeRange }) {
  const start = localStamp(range.from, range.timezone);
  const end = localStamp(range.to, range.timezone);
  return <div className="rounded-lg border border-fx-border p-2 [overflow-wrap:anywhere]">
    <p className="font-semibold">{name}</p>
    {start && end ? <p>{start} – {end}</p> : <p>Local time unavailable</p>}
    <p className="text-xs text-fx-muted">{displayUtc(range.from)} – {displayUtc(range.to)}</p>
  </div>;
}
