import React, { useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { useInstallation } from '../installation';
import { createOutput, outputEndpointValid, outputScope, outputSources, type CreatedOutput, type OutputDraft, type OutputSource } from './outputsApi';

export function OutputForm({ onCreated, onCancel }: { onCreated: (result: CreatedOutput) => void; onCancel: () => void }) {
  const { profile } = useInstallation();
  const [name, setName] = useState('');
  const [kind, setKind] = useState<OutputDraft['kind']>('webhook');
  const [endpoint, setEndpoint] = useState('');
  const [topic, setTopic] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [trigger, setTrigger] = useState<OutputDraft['trigger']>('periodic');
  const [interval, setInterval] = useState('1000');
  const [sourceKind, setSourceKind] = useState<'signal' | 'model_field'>('signal');
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [next, setNext] = useState<string | null>(null);
  const [options, setOptions] = useState<OutputSource[]>([]);
  const [selected, setSelected] = useState<OutputSource[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const cursor = cursors[cursors.length - 1];

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setOptions([]); setNext(null); setError('');
    const timer = window.setTimeout(() => {
      outputSources(sourceKind, query, controller.signal, cursor || undefined).then(page => {
        if (!controller.signal.aborted) { setOptions(page.items.filter(item => !!item.point_id)); setNext(page.next_cursor || null); }
      }).catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 409 && cursor) setCursors([null]);
        else setError('Could not load eligible sources.');
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [sourceKind, query, cursor]);

  function toggle(source: OutputSource) {
    setSelected(old => old.some(item => item.point_id === source.point_id)
      ? old.filter(item => item.point_id !== source.point_id) : [...old, source]);
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    const ms = Number(interval);
    if (!name.trim() || !outputEndpointValid(endpoint.trim(), kind) || !selected.length || selected.length > 50 ||
      !/^\d+$/.test(interval) || ms < 1000 || ms > 3600000) {
      setError('Check the name, TLS endpoint, source selection and interval.'); return;
    }
    if (kind === 'mqtt' && (!profile?.installation_id ||
      !topic.startsWith('factorix/' + profile.installation_id + '/') || /[+#]/.test(topic))) {
      setError('Use a topic under factorix/<installation_id>/ without wildcards.'); return;
    }
    setBusy(true); setError('');
    try {
      const scope = outputScope(selected);
      const result = await createOutput({
        name: name.trim(), kind, endpoint: endpoint.trim(), ...scope, trigger, interval_ms: ms,
        ...(kind === 'mqtt' ? { topic: topic.trim(), ...(username ? { username } : {}), ...(password ? { password } : {}) } : {}),
      });
      setPassword(''); onCreated(result);
    } catch { setError('Could not confirm creation. Refresh outputs before trying again.'); }
    finally { setBusy(false); }
  }
  return <Card title="Create output" subtitle="New outputs start as drafts. Activate only after reviewing the destination.">
    <form className="space-y-3" onSubmit={submit}>
      <label className="block text-[13px] font-semibold">Name
        <input required maxLength={128} className="fx-input mt-1 w-full" value={name} onChange={e => setName(e.target.value)} />
      </label>
      <label className="block text-[13px] font-semibold">Transport
        <select className="fx-input mt-1 w-full" value={kind} onChange={e => {
          setKind(e.target.value as OutputDraft['kind']); setPassword(''); setUsername(''); setTopic(''); setEndpoint('');
        }}><option value="webhook">Webhook</option><option value="mqtt">MQTT</option></select>
      </label>
      <label className="block text-[13px] font-semibold">TLS endpoint
        <input required className="fx-input mt-1 w-full" placeholder={kind === 'mqtt' ? 'mqtts://broker.example:8883' : 'https://example.com/receive'}
          value={endpoint} onChange={e => setEndpoint(e.target.value)} />
      </label>
      {kind === 'mqtt' && <>
        <label className="block text-[13px]">Topic
          <input required className="fx-input mt-1 w-full" value={topic} onChange={e => setTopic(e.target.value)} />
        </label>
        <p className="text-xs text-[#657794]">Prefix · factorix/{profile?.installation_id || 'installation ID'}/</p>
        <label className="block text-[13px]">Username (optional)
          <input autoComplete="off" className="fx-input mt-1 w-full" value={username} onChange={e => setUsername(e.target.value)} />
        </label>
        <label className="block text-[13px]">Password (optional)
          <input type="password" autoComplete="new-password" className="fx-input mt-1 w-full" value={password} onChange={e => setPassword(e.target.value)} />
        </label>
      </>}
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-[13px]">Trigger
          <select className="fx-input mt-1 w-full" value={trigger} onChange={e => setTrigger(e.target.value as OutputDraft['trigger'])}>
            <option value="periodic">Periodic</option><option value="change">Change</option>
          </select>
        </label>
        <label className="text-[13px]">Interval (ms)
          <input type="number" min={1000} max={3600000} required className="fx-input mt-1 w-full" value={interval}
            onChange={e => setInterval(e.target.value)} />
        </label>
      </div>
      <fieldset className="space-y-2 rounded-lg border border-[#E3EAF3] p-3">
        <legend className="px-1 text-[13px] font-semibold">Sources ({selected.length}/50)</legend>
        <select aria-label="Source type" className="fx-input" value={sourceKind} onChange={e => {
          setSourceKind(e.target.value as 'signal' | 'model_field'); setQuery(''); setCursors([null]);
        }}><option value="signal">Signals</option><option value="model_field">Model fields</option></select>
        <SearchField label="Search output sources" placeholder="Search name or path" value={query}
          onChange={value => { setQuery(value); setCursors([null]); }} />
        {loading && <p role="status">Loading sources…</p>}
        {!loading && !options.length && <p className="text-xs">No eligible sources found.</p>}
        <div className="max-h-52 overflow-auto divide-y divide-[#E3EAF3]">
          {options.map(item => <label key={item.point_id} className="flex items-start gap-2 py-2 text-[13px]">
            <input type="checkbox" checked={selected.some(s => s.point_id === item.point_id)}
              disabled={selected.length >= 50 && !selected.some(s => s.point_id === item.point_id)} onChange={() => toggle(item)} />
            <span>{item.label}<span className="block text-xs text-[#657794]">{item.origin_name} · {item.path}</span></span>
          </label>)}
        </div>
        <div className="flex items-center gap-2">
          <Button type="button" size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
          <span className="text-xs">Page {cursors.length}</span>
          <Button type="button" size="sm" variant="outline" disabled={!next} onClick={() => { if (next) setCursors(old => [...old, next]); }}>Next</Button>
        </div>
        {selected.map(item => <div key={item.point_id} className="flex items-center justify-between gap-2 text-xs">
          <span>{item.label} · {item.origin_name}</span><Button type="button" size="sm" variant="ghost" onClick={() => toggle(item)}>Remove</Button>
        </div>)}
      </fieldset>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex gap-2">
        <Button type="submit" loading={busy} disabled={!selected.length}>Create draft</Button>
        <Button type="button" variant="outline" disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  </Card>;
}
