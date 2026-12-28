import { InlineNotice } from '../../components/common/InlineNotice';
import { Checkbox as CheckboxControl, TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { api, ApiError } from '../../api/client';
import { Plus, X } from 'lucide-react';
import { triggerNames } from './OutputTable';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { OutputPayloadPreview } from './OutputPayloadPreview';
import { SearchField } from '../../components/common/SearchPicker';
import { alarmGet, alarmUrl, type Page, type Rule } from '../alarms/alarmApi';
import { useInstallation } from '../installation';
import { createOutput, outputSetupHint, outputEndpointValid, outputPolicy, outputScope, outputSources, type CreatedOutput, type OutputDraft, type OutputSource, type OutputTrigger } from './outputsApi';

type EventSource = { id: string; name: string };
function EventSourcePicker({ kind, selected, onChange }: {
  kind: 'alarm' | 'report'; selected: EventSource[]; onChange: (items: EventSource[]) => void;
}) {
  const [query, setQuery] = useState('');
  const [pages, setPages] = useState<(string | null)[]>([null]);
  const [page, setPage] = useState<Page<EventSource> | null>(null);
  const [error, setError] = useState('');
  const cursor = pages[pages.length - 1];
  useEffect(() => {
    const controller = new AbortController();
    setPage(null); setError('');
    const timer = window.setTimeout(() => {
      const request = kind === 'alarm'
        ? alarmGet<Page<Rule>>(alarmUrl('/rules', { q: query.trim(), limit: '50', cursor }), controller.signal)
            .then(result => ({ ...result, items: result.items.filter(rule => !rule.read_only) }))
        : api<Page<EventSource>>('/api/v1/reports/templates?' + new URLSearchParams({
            q: query.trim(), limit: '50', ...(cursor ? { cursor } : {}),
          }), { signal: controller.signal, cache: 'no-store' });
      request.then(result => { if (!controller.signal.aborted) setPage(result); })
        .catch(() => { if (!controller.signal.aborted) setError('Could not load authorized event sources.'); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [kind, query, cursor]);
  return <fieldset className="space-y-2 rounded-card border border-fx-border p-3">
    <legend className="px-1 text-[13px] font-semibold">{kind === 'alarm' ? 'Alarm rules' : 'Report templates'} ({selected.length}/50)</legend>
    <SearchField label="Search event sources" placeholder="Search by name" value={query}
      onChange={value => { setQuery(value); setPages([null]); }} />
    {error && <InlineNotice>{error}</InlineNotice>}
    {!page && !error && <p role="status">Loading sources…</p>}
    {page && !page.items.length && <p>No eligible sources found.</p>}
    <div className="max-h-48 overflow-auto divide-y divide-fx-border">
      {page?.items.map(item => <label key={item.id} className="flex gap-2 py-2">
        <CheckboxControl checked={selected.some(s => s.id === item.id)}
          disabled={selected.length >= 50 && !selected.some(s => s.id === item.id)}
          onChange={e => onChange(e.target.checked ? [...selected, item] : selected.filter(s => s.id !== item.id))} />
        {item.name}
      </label>)}
    </div>
    <div className="flex items-center gap-2">
      <Button type="button" size="sm" variant="outline" disabled={pages.length < 2} onClick={() => setPages(old => old.slice(0, -1))}>Previous</Button>
      <span>Page {pages.length}</span>
      <Button type="button" size="sm" variant="outline" disabled={!page?.next_cursor} onClick={() => {
        if (page?.next_cursor) setPages(old => [...old, page.next_cursor!]);
      }}>Next</Button>
    </div>
    {selected.map(item => <div key={item.id} className="flex items-center justify-between">
      <span>{item.name}</span><Button type="button" size="sm" variant="ghost" onClick={() => onChange(selected.filter(s => s.id !== item.id))}>Remove</Button>
    </div>)}
  </fieldset>;
}
export function OutputForm({ triggers, initialSource, onCreated, onCancel }: { initialSource?: OutputSource; triggers: OutputTrigger[]; onCreated: (result: CreatedOutput) => void; onCancel: () => void }) {
  const { profile } = useInstallation();
  const [name, setName] = useState('');
  const [kind, setKind] = useState<OutputDraft['kind']>('webhook');
  const [endpoint, setEndpoint] = useState('');
  const [topic, setTopic] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [trigger, setTrigger] = useState<OutputDraft['trigger']>('periodic');
  const [qos, setQos] = useState<0 | 1>(1);
  const [threshold, setThreshold] = useState('');
  const [interval, setInterval] = useState('1000');
  const [sourceKind, setSourceKind] = useState<'signal' | 'model_field'>(initialSource?.grant.source_kind === 'model_field' ? 'model_field' : 'signal');
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [next, setNext] = useState<string | null>(null);
  const [options, setOptions] = useState<OutputSource[]>([]);
  const [selected, setSelected] = useState<OutputSource[]>(() => initialSource ? [initialSource] : []);
  const [events, setEvents] = useState<EventSource[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const cursor = cursors[cursors.length - 1];
  const eventTrigger = trigger === 'alarm' || trigger === 'report';


  useEffect(() => {
    if (eventTrigger) { setLoading(false); return; }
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
  }, [sourceKind, query, cursor, eventTrigger]);

  function toggle(source: OutputSource) {
    setSelected(old => old.some(item => item.point_id === source.point_id)
      ? old.filter(item => item.point_id !== source.point_id) : [...old, source]);
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    const ms = Number(interval);
    if (!name.trim() || !outputEndpointValid(endpoint.trim(), kind) || !(eventTrigger ? events.length : selected.length) || (eventTrigger ? events.length : selected.length) > 50 ||
      (!eventTrigger && (!/^\d+$/.test(interval) || ms < 1000 || ms > 3600000))) {
      setError('Check the name, TLS endpoint, source selection and interval.'); return;
    }
    if (kind === 'mqtt' && Boolean(username) !== Boolean(password)) {
      setError('Enter both broker credentials or leave both fields empty.'); return;
    }
    if (kind === 'mqtt' && (!profile?.installation_id ||
      !topic.trim().startsWith('factorix/' + profile.installation_id + '/') || /[+#]/.test(topic))) {
      setError('Use a topic under factorix/<installation_id>/ without wildcards.'); return;
    }
    let policy;
    try {
      policy = outputPolicy(kind, trigger, qos, threshold);
    } catch (err) {
      setError(err instanceof RangeError ? err.message : 'Check the delivery settings.'); return;
    }
    setBusy(true); setError('');
    try {
      const selection = eventTrigger ? {
        scope: trigger === 'alarm' ? { rule_ids: events.map(item => item.id) } : { report_ids: events.map(item => item.id) }, point_ids: [],
      } : outputScope(selected);
      const result = await createOutput({
        name: name.trim(), kind, endpoint: endpoint.trim(), ...selection, ...policy, trigger, interval_ms: eventTrigger ? 1000 : ms,
        ...(kind === 'mqtt' ? { topic: topic.trim(), ...(username ? { username } : {}), ...(password ? { password } : {}) } : {}),
      });
      setPassword(''); onCreated(result);
    } catch (err) {
      const hint = err instanceof ApiError ? outputSetupHint(err.code) : null;
      setError(hint || (err instanceof ApiError && err.status === 422
        ? 'Check the destination, delivery settings and selected sources.'
        : 'Could not confirm creation. Refresh outputs before trying again.'));
    }
    finally { setBusy(false); }
  }
  return <Card title="Create output" subtitle="New outputs start as drafts. Activate only after reviewing the destination.">
    <form className="space-y-3" onSubmit={submit}>
      <div className="grid gap-3 sm:grid-cols-2">
      <label className="fx-field-label block">Name
        <InputControl required maxLength={160} className="mt-1 w-full" value={name} onChange={e => setName(e.target.value)} />
      </label>
      <label className="fx-field-label block">Transport
        <SelectControl className="mt-1 w-full" value={kind} onChange={e => {
          setKind(e.target.value as OutputDraft['kind']); setQos(1); setPassword(''); setUsername(''); setTopic(''); setEndpoint('');
        }}><option value="webhook">Webhook</option><option value="mqtt">MQTT</option></SelectControl>
      </label>
      <label className="fx-field-label block sm:col-span-2">TLS endpoint
        <InputControl required maxLength={512} className="mt-1 w-full" placeholder={kind === 'mqtt' ? 'mqtts://broker.example:8883' : 'https://example.com/receive'}
          value={endpoint} onChange={e => setEndpoint(e.target.value)} />
      </label>
      {kind === 'mqtt' && <>
        <label className="fx-field-label block sm:col-span-2">Topic
          <InputControl required maxLength={255} className="mt-1 w-full" value={topic} onChange={e => setTopic(e.target.value)} />
        </label>
        <p className="break-all text-xs text-fx-muted sm:col-span-2">Prefix · factorix/{profile?.installation_id || 'installation ID'}/</p>
        <label className="fx-field-label block">Username (optional)
          <InputControl maxLength={256} autoComplete="off" className="mt-1 w-full" value={username} onChange={e => setUsername(e.target.value)} />
        </label>
        <label className="fx-field-label block">Password (optional)
          <InputControl type="password" maxLength={4096} autoComplete="new-password" className="mt-1 w-full" value={password} onChange={e => setPassword(e.target.value)} />
        </label>
      </>}
        <label className="fx-field-label">Trigger
          <SelectControl className="mt-1 w-full" value={trigger} onChange={e => {
            setTrigger(e.target.value as OutputDraft['trigger']);
            setQos(1); setThreshold(''); setSelected([]); setEvents([]);
          }}>
            {triggers.map(value => <option key={value} value={value}>{triggerNames[value]}</option>)}
          </SelectControl>
        </label>
        {!eventTrigger && <label className="fx-field-label">Interval (ms)
          <InputControl type="number" min={1000} max={3600000} required className="mt-1 w-full" value={interval}
            onChange={e => setInterval(e.target.value)} />
        </label>}
        {kind === 'mqtt' && <label className="fx-field-label block">Quality of service
          <SelectControl className="mt-1 w-full" value={eventTrigger ? 1 : qos} disabled={eventTrigger}
            onChange={e => setQos(e.target.value === '0' ? 0 : 1)}>
            <option value="1">QoS 1 · Broker acknowledgement</option>
            {!eventTrigger && <option value="0">QoS 0 · Best effort</option>}
          </SelectControl>
          <span className="mt-1 block font-normal text-fx-muted">
            {eventTrigger || qos === 1 ? 'The broker may receive duplicates. Deduplicate by event ID.'
              : 'No acknowledgement, retry or replay. Samples may be lost.'}
          </span>
        </label>}
        {trigger === 'change' && <label className="fx-field-label block">Deadband (optional)
          <InputControl type="number" min="0" step="any" className="mt-1 w-full" value={threshold}
            placeholder="Any change" onChange={e => setThreshold(e.target.value)} />
          <span className="mt-1 block font-normal text-fx-muted">
            Send numeric changes larger than this amount in each source’s unit. Quality changes always trigger a send.
          </span>
        </label>}
      </div>
      {eventTrigger ? <EventSourcePicker key={trigger} kind={trigger as 'alarm' | 'report'} selected={events} onChange={setEvents} /> :
      <fieldset className="space-y-2 rounded-card border border-fx-border p-3">
        <legend className="px-1 text-[13px] font-semibold">Sources ({selected.length}/50)</legend>
        <SelectControl aria-label="Source type" value={sourceKind} onChange={e => {
          setSourceKind(e.target.value as 'signal' | 'model_field'); setQuery(''); setCursors([null]);
        }}><option value="signal">Signals</option><option value="model_field">Model fields</option></SelectControl>
        <SearchField label="Search output sources" placeholder="Search name or path" value={query}
          onChange={value => { setQuery(value); setCursors([null]); }} />
        {loading && <p role="status">Loading sources…</p>}
        {!loading && !error && !options.length && <p className="text-xs">No eligible sources found.</p>}
        <div className="max-h-52 overflow-auto divide-y divide-fx-border">
          {options.map(item => <label key={item.point_id} className="flex items-start gap-2 py-2 text-[13px]">
            <CheckboxControl checked={selected.some(s => s.point_id === item.point_id)}
              disabled={selected.length >= 50 && !selected.some(s => s.point_id === item.point_id)} onChange={() => toggle(item)} />
            <span>{item.label}<span className="block text-xs text-fx-muted">{item.origin_name} · {item.path}</span></span>
          </label>)}
        </div>
        <div className="flex items-center gap-2">
          <Button type="button" size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
          <span className="text-xs">Page {cursors.length}</span>
          <Button type="button" size="sm" variant="outline" disabled={!next} onClick={() => { if (next) setCursors(old => [...old, next]); }}>Next</Button>
        </div>
        {selected.map(item => <div key={item.point_id} className="flex items-center justify-between gap-2 text-xs">
          <span className="min-w-0 break-words">{item.origin_name} · {item.path}<code className="block text-fx-muted">{item.point_id}</code></span><Button type="button" size="sm" variant="ghost" onClick={() => toggle(item)}>Remove</Button>
        </div>)}
      </fieldset>}
      <OutputPayloadPreview kind={kind} trigger={trigger} qos={kind === 'mqtt' ? qos : null} />
      {error && <InlineNotice>{error}</InlineNotice>}
      <div className="flex gap-2">
        <Button type="submit" icon={<Plus size={15} />} loading={busy} disabled={eventTrigger ? !events.length : !selected.length}>Create draft</Button>
        <Button type="button" variant="outline" icon={<X size={15} />} disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  </Card>;
}
