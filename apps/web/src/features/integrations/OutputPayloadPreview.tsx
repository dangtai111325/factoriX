import React, { useState } from 'react';
import { Copy, Download } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Checkbox, Select } from '../../components/common/FormControls';
import type { Output } from './outputsApi';
import examples from './output-v1.examples.json';
import schema from './output-v1.schema.json';

// Only a transport policy reaches this component. The fixtures match the producer's bytes in
// apps/center/tests/contracts/test_output_v1.py. Never load a delivery body or read live telemetry.
type Policy = Pick<Output, 'trigger' | 'kind' | 'qos'>;
type Example = keyof typeof examples;
const labels: Record<Example, string> = {
  periodic: 'Temperature reading',
  change: 'Large counter and text code',
  unusable: 'Stale reading and missing data',
  alarm: 'Alarm activated',
  alarm_ack: 'Same alarm acknowledged',
  report: 'Report completed',
  partial: 'Partial report',
  test: 'Synthetic connection test',
};

const scenarios: Record<Output['trigger'], Example[]> = {
  periodic: ['periodic', 'change', 'unusable', 'test'],
  change: ['change', 'periodic', 'unusable', 'test'],
  alarm: ['alarm', 'alarm_ack', 'test'],
  report: ['report', 'partial', 'test'],
};

export function exampleBody(policy: Policy, requested: Example, replay: boolean) {
  const options = scenarios[policy.trigger];
  const key = options.includes(requested) ? requested : options[0];
  const canReplay = key !== 'test' && !(policy.kind === 'mqtt' && policy.qos === 0);
  const message = { ...examples[key], replay: canReplay && replay };
  return { key, message, canReplay, options, raw: JSON.stringify(message) };
}

function downloadSchema() {
  const content = JSON.stringify(schema, null, 2);
  const url = URL.createObjectURL(new Blob([content], { type: 'application/schema+json' }));
  try {
    const link = document.createElement('a');
    link.href = url;
    link.download = 'factorix-output-v1.schema.json';
    link.click();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

const hints: Record<Output['trigger'], string> = {
  periodic: 'Use each point’s origin and acquisition time. Check usable, quality and freshness before acting on a reading.',
  change: 'Each message includes the full snapshot. Large integer values and text codes travel as strings. Preserve leading zeros.',
  alarm: 'Match type to alarm.transition. Each transition has its own event ID. Group transitions by origin and incident ID.',
  report: 'The event ID equals the run ID. Check status before importing results. Downloading a file requires separate permission for the run.',
};

function ExamplePanel(policy: Policy) {
  const [selected, setSelected] = useState<Example>(policy.trigger);
  const [replay, setReplay] = useState(false);
  const [notice, setNotice] = useState('');
  const { key, options, canReplay, message, raw } = exampleBody(policy, selected, replay);
  const bestEffort = policy.kind === 'mqtt' && policy.qos === 0;
  async function copy() {
    try {
      await navigator.clipboard.writeText(raw);
      setNotice('Compact example JSON copied.');
    } catch {
      setNotice('Copy unavailable. Select the JSON below to copy it manually.');
    }
  }
  return <div className="mt-3 space-y-3 text-[13px]">
    <p>All IDs, values and times are fictional. Preview reads no live data and sends nothing.
      {' '}Use Send test separately to contact the destination.</p>
    <div className="flex flex-wrap items-end gap-3">
      <label className="fx-field-label max-w-full">Example
        <Select className="mt-1 block w-full" value={key} onChange={event => {
          setSelected(event.target.value as Example); setReplay(false); setNotice('');
        }}>
          {options.map(value => <option key={value} value={value}>{labels[value]}</option>)}
        </Select>
      </label>
      {canReplay && <label className="flex items-center gap-2 py-2">
        <Checkbox checked={replay} onChange={event => { setReplay(event.target.checked); setNotice(''); }} />
        Show manual replay
      </label>}
      <div className="flex flex-wrap gap-2 sm:ml-auto">
        <Button type="button" size="sm" variant="outline" icon={<Copy size={14} />} onClick={() => void copy()}>Copy JSON</Button>
        <Button type="button" size="sm" variant="outline" icon={<Download size={14} />} onClick={() => {
          try { downloadSchema(); setNotice('Schema download requested.'); }
          catch { setNotice('Could not download the schema in this browser.'); }
        }}>Download schema</Button>
      </div>
    </div>
    <div className="flex flex-wrap items-center justify-between gap-1 text-xs text-fx-muted">
      <span role="status">{notice}</span>
      <span>v1 · {new TextEncoder().encode(raw).length} bytes in compact JSON</span>
    </div>
    <pre tabIndex={0} aria-label="Example payload" className="max-h-72 overflow-auto rounded-control border border-fx-border bg-slate-50 p-3 text-xs text-fx-ink">
      {JSON.stringify(message, null, 2)}
    </pre>
    <ul className="list-disc space-y-1 pl-4 text-fx-muted">
      <li>{message.test ? 'A connection test carries no production data. Exclude it from business processing.' : hints[policy.trigger]}</li>
      {!message.test && <li>
        {message.replay ? 'A manual replay keeps the original event ID. ' : ''}
        Deduplicate by origin_id and event_id within the receiving account.
        {!bestEffort && ' A retry may arrive with replay set to false.'}
      </li>}
      <li>{policy.kind === 'webhook'
        ? 'Verify the webhook signature against the original body bytes. Return HTTP 2xx after durable receipt.'
        : bestEffort ? 'QoS 0 is best effort. There is no acknowledgement, retry or manual replay.'
          : 'QoS 1 confirms broker receipt. Track subscriber processing separately.'}</li>
    </ul>
  </div>;
}

export function OutputPayloadPreview({ kind, trigger, qos }: Policy) {
  return <details className="min-w-0 rounded-card border border-fx-border bg-white p-3">
    <summary className="cursor-pointer text-[13px] font-semibold text-fx-ink">
      Preview payload <span className="font-normal text-fx-muted">· Local examples only</span>
    </summary>
    <ExamplePanel key={kind + trigger + qos} kind={kind} trigger={trigger} qos={qos} />
  </details>;
}
