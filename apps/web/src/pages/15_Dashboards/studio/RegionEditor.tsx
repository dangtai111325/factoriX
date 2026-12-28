import React, { useState } from 'react';
import { Dialog } from '../../13_DataModels/ui';
import { Button } from '../../../components/common/Button';
import { bounds, parseVertices, rectangle, validateVertices, type Region, type RegionKind } from '../../../features/dashboard/regionGeometry';

function blank() {
  return { name: '', color: '#2A82E7', limits: ['', '', '', ''], text: '' };
}

function initial(region: Region | undefined) {
  if (!region) return blank();
  const valid = validateVertices(region.vertices, 'rectangle');
  return {
    name: region.label || '', color: region.color || '#2A82E7',
    limits: valid.error ? blank().limits : bounds(valid.vertices).map(String),
    text: region.vertices.map(v => v.join(', ')).join('\n'),
  };
}

export function RegionEditor({ value, kind, onChange, id }: {
  value: Region[]; kind: RegionKind; onChange: (items: Region[]) => void; id: string;
}) {
  const [editing, setEditing] = useState<number | null>(null);
  const [draft, update] = useState(blank);
  const [error, warn] = useState('');
  const open = (i: number) => {
    update(initial(value[i]));
    setEditing(i);
    warn('');
  };
  const apply = () => {
    if (editing === null) return;
    const [x1, x2, y1, y2] = draft.limits.map(Number);
    if (kind === 'rectangle' && (draft.limits.some(n => !n.trim()) || !(x1 < x2 && y1 < y2))) {
      warn('Complete both axes. Each minimum must be below its maximum.');
      return;
    }
    const input = kind === 'rectangle' ? validateVertices(rectangle(x1, x2, y1, y2), kind) : parseVertices(draft.text);
    if (input.error) { warn(input.error); return; }
    let index = 1;
    while (value.some(region => region.id === 'reg_' + index)) index++;
    const next = [...value];
    next[editing] = {
      id: value[editing]?.id || 'reg_' + index, label: draft.name.trim(), color: draft.color, vertices: input.vertices,
    };
    onChange(next);
    setEditing(null);
  };
  const labels = ['X minimum', 'X maximum', 'Y minimum', 'Y maximum'];
  return <div className="space-y-2">
    <p className="text-xs text-fx-muted">Use limits in the same units as the X and Y signals. Overlapping regions count each point once.</p>
    {value.map((region, i) => {
      const check = validateVertices(region.vertices, kind);
      return <div key={i} className="rounded-lg border border-fx-border p-2 text-xs">
        <p className="font-semibold [overflow-wrap:anywhere]">{region.label || 'Region ' + (i + 1)}</p>
        {check.error ? <p role="alert" className="text-red-700">{check.error}</p>
          : <p>{check.vertices.length} vertices</p>}
        <div className="flex flex-wrap gap-1">
          <Button size="sm" variant="ghost" onClick={() => open(i)} aria-label={'Edit region ' + (i + 1)}>Edit</Button>
          <Button size="sm" variant="ghost" onClick={() => onChange(value.filter((_, j) => i !== j))}
            aria-label={'Remove region ' + (i + 1)}>Remove</Button>
        </div>
      </div>;
    })}
    <Button id={id} size="sm" variant="outline" disabled={value.length >= 5} onClick={() => open(value.length)}>
      Add {kind} · {value.length}/5
    </Button>
    <Dialog open={editing !== null} title={(editing === value.length ? 'Add ' : 'Edit ') + kind}
      onClose={() => setEditing(null)} width="sm"
      footer={<div className="flex gap-2">
        <Button variant="ghost" onClick={() => setEditing(null)}>Cancel</Button>
        <Button onClick={apply}>Apply region</Button>
      </div>}>
      <div className="space-y-3 text-[13px]">
        <label className="fx-field-label block">Region label
          <input className="fx-input" maxLength={60} value={draft.name} placeholder="e.g. Normal operation"
            onChange={e => update({ ...draft, name: e.target.value })} />
        </label>
        <label className="flex items-center gap-2">Region color
          <input type="color" value={draft.color} onChange={e => update({ ...draft, color: e.target.value })} />
        </label>
        {kind === 'rectangle' ? <div className="grid grid-cols-2 gap-3">
          {labels.map((label, i) => <label key={label} className="fx-field-label">{label}
            <input type="number" step="any" className="fx-input" value={draft.limits[i]}
              onChange={e => update({ ...draft, limits: draft.limits.map((v, j) => i === j ? e.target.value : v) })} />
          </label>)}
        </div> : <label className="fx-field-label block">Vertices · one X, Y pair per line
          <textarea className="fx-input min-h-32 font-mono" value={draft.text} placeholder={'0, 0\n5, 0\n0, 5'}
            onChange={e => update({ ...draft, text: e.target.value })} />
          <span className="text-xs text-fx-muted">Go around the perimeter in order. The last vertex connects back to the first.</span>
        </label>}
        {error && <p role="alert" className="text-red-700">{error}</p>}
      </div>
    </Dialog>
  </div>;
}
