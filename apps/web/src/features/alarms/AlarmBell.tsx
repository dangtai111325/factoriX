import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useEffect, useRef, useState } from 'react';
import { Bell } from 'lucide-react';
import { Link } from 'react-router-dom';
import { alarmStateLabel, severityLabels } from './alarmLabels';
import { alarmGet, type Counts, type Incident, type Page } from './alarmApi';

export function AlarmBell() {
  const [open, setOpen] = useState(false);
  const [counts, setCounts] = useState<Counts | null>(null);
  const [items, setItems] = useState<Incident[] | null>(null);
  const [error, setError] = useState('');
  const ref = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    const load = () => alarmGet<Counts>('/counts', controller.signal).then(data => {
      if (!controller.signal.aborted) { setCounts(data); setError(''); }
    }).catch(() => { if (!controller.signal.aborted) { setCounts(null); setError('Alarm counts unavailable.'); } });
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setItems(null);
    alarmGet<Page<Incident>>('/incidents?state=needs_action&limit=8', controller.signal).then(page => {
      if (!controller.signal.aborted) setItems(page.items);
    }).catch(() => { if (!controller.signal.aborted) setError('Could not load alarms needing action.'); });
    const outside = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const escape = (e: KeyboardEvent) => { if (e.key === 'Escape') { setOpen(false); button.current?.focus(); } };
    document.addEventListener('mousedown', outside); document.addEventListener('keydown', escape);
    return () => { controller.abort(); document.removeEventListener('mousedown', outside); document.removeEventListener('keydown', escape); };
  }, [open]);
  return <div className="relative" ref={ref}>
    <button type="button" ref={button} aria-label={'Alarms needing action' + (counts ? ': ' + counts.needs_action : '')}
      aria-expanded={open} onClick={() => setOpen(v => !v)}
      className="relative flex h-9 w-9 items-center justify-center rounded-control border border-fx-border bg-white text-fx-body hover:bg-fx-bg-soft">
      <Bell size={16} />
      {counts && counts.needs_action > 0 && <span className="absolute -right-1 -top-1 min-w-4 rounded-full bg-[#D9141D] px-1 text-[10px] font-bold text-white">{counts.needs_action}</span>}
    </button>
    {open && <div className="absolute right-0 top-full z-50 mt-2 w-[min(340px,85vw)] rounded-card border border-fx-border-strong bg-white shadow-xl">
      <div className="flex items-center justify-between gap-2 border-b border-fx-border p-3 text-[13px]">
        <strong>Alarms needing action</strong>
        <Link to="/alarms/active?state=needs_action" onClick={() => setOpen(false)} className="text-[#1D63BD] underline">View all</Link>
      </div>
      {error && <InlineNotice className="my-2">{error}</InlineNotice>}
      {!items && !error && <p role="status" className="p-3 text-xs">Loading alarms…</p>}
      {items?.length === 0 && <p className="p-3 text-xs text-fx-muted">No alarms need action.</p>}
      <ul className="max-h-72 overflow-auto divide-y divide-fx-border">
        {items?.map(item => <li key={item.id} className="p-3 text-[13px]">
          <strong>{item.rule_name}</strong><p className="text-xs text-fx-muted">{severityLabels[item.severity]} · {alarmStateLabel(item.state)} · {item.source_label}</p>
        </li>)}
      </ul>
    </div>}
  </div>;
}
