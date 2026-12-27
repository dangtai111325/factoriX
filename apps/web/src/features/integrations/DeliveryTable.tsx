import { useState } from 'react';
import { RotateCw } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { DataTable } from '../../components/common/DataTable';
import { StatusBadge } from '../../components/common/StatusBadge';
import { serverNowMs } from '../../lib/serverClock';
import { deliveryReason, displayTime } from './OutputTable';
import { deliveryOutcome, replayBlockReason, type Delivery, type Output } from './outputsApi';

function status(item: Delivery, success: string) {
  switch (item.status) {
    case 'SUCCESS': return <StatusBadge status="GOOD" label={success} />;
    case 'SENDING': return <StatusBadge status="RUNNING" label="Sending" />;
    case 'PENDING': return <StatusBadge status="QUEUED" label={item.attempts ? 'Retry scheduled' : 'Queued'} />;
    case 'FAILED': return <StatusBadge status="FAILED" label="Failed" />;
    case 'CANCELLED': return <StatusBadge status="CANCELLED" label="Cancelled" />;
  }
}

export function DeliveryTable({ rows, output, replay }: {
  rows: Delivery[]; output: Output; replay: (item: Delivery) => void;
}) {
  const bestEffort = output.kind === 'mqtt' && output.qos === 0;
  const success = bestEffort ? 'Best effort' : output.kind === 'mqtt' ? 'Acknowledged' : 'Accepted';
  const [selected, setSelected] = useState('');
  const item = rows.find(row => row.id === selected);
  const blocked = item ? replayBlockReason(output, item, serverNowMs()) : null;
  if (!rows.length) return <p className="py-8 text-center text-fx-muted">No deliveries recorded for this output.</p>;
  return <>
    <DataTable label="Deliveries" minWidth={720} rows={rows} rowKey={row => row.id} columns={[
      { key: 'time', label: 'Queued at', render: row => displayTime(row.created_at) },
      { key: 'type', label: 'Type', render: row => row.test ? 'Test' : row.replay ? 'Replay' : 'Live' },
      { key: 'state', label: 'Status', render: row => status(row, success) },
      { key: 'attempts', label: 'Attempts', render: row => row.attempts },
      { key: 'result', label: 'Outcome', render: row => row.next_attempt_at
        ? 'Next attempt ' + displayTime(row.next_attempt_at)
        : row.last_error ? deliveryReason(row.last_error)
        : row.status === 'SUCCESS' ? deliveryOutcome(output) : '—' },
      { key: 'details', label: 'Actions', className: 'text-right', render: row =>
        <Button variant="outline" size="sm" aria-expanded={selected === row.id}
          aria-label={'Delivery details for ' + row.event_id}
          onClick={() => setSelected(selected === row.id ? '' : row.id)}>Details</Button> },
    ]} />
    {item && <section className="mt-3 space-y-3 rounded-control border border-fx-border bg-slate-50 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-fx-ink">Delivery details · {displayTime(item.created_at)}</h3>
        {!blocked
          && <Button size="sm" variant="outline" icon={<RotateCw size={14} />}
            onClick={() => replay(item)}>Replay</Button>}
      </div>
      <div className="grid gap-2 text-[12px] sm:grid-cols-2">
        <p className="break-all">Event <code>{item.event_id}</code></p>
        <p className="break-all">Delivery <code>{item.id}</code></p>
        <p>Output revision {item.revision}</p>
        {!bestEffort && !item.test && item.status === 'FAILED' && <p>Replay deadline {displayTime(item.expires_at)}</p>}
      </div>
      {blocked && item.status === 'FAILED' && <p className="text-xs text-fx-muted">Replay unavailable. {blocked}</p>}
      {!item.test && !bestEffort && <p className="text-xs text-fx-muted">
        Retries and manual replays reuse the event ID. Check the receiver’s records before replaying a failed delivery.
      </p>}
      {item.attempt_history?.length > 0 && <DataTable rows={item.attempt_history} rowKey={attempt => attempt.id}
        label="Delivery attempts" minWidth={640} columns={[
          { key: 'time', label: 'Started', render: attempt => displayTime(attempt.started_at) },
          { key: 'id', label: 'Attempt ID', render: attempt => <code className="text-xs">{attempt.id}</code> },
          { key: 'status', label: 'Status', render: attempt => <StatusBadge
            status={attempt.status === 'SUCCESS' ? 'GOOD' : attempt.status === 'RETRY' ? 'WARN' : attempt.status}
            label={attempt.status === 'SUCCESS' ? success : attempt.status === 'RETRY' ? 'Retry' :
              attempt.status === 'SENDING' ? 'Sending' : attempt.status === 'FAILED' ? 'Failed' : 'Cancelled'} /> },
          { key: 'reason', label: 'Outcome', render: attempt => <>
            {attempt.reason ? deliveryReason(attempt.reason) : '—'}
            {attempt.http_status && <span className="ml-2 text-[12px] text-fx-muted">HTTP {attempt.http_status}</span>}
          </> },
          { key: 'duration', label: 'Duration', render: attempt => attempt.finished_at
            ? Math.max(0, Date.parse(attempt.finished_at) - Date.parse(attempt.started_at)) + ' ms' : '—' },
          { key: 'size', label: 'Bytes', render: attempt => attempt.payload_bytes.toLocaleString() },
        ]} />}
      {item.status === 'SUCCESS' && output.kind === 'mqtt' &&
        <p className="text-[12px] text-fx-muted">{bestEffort
          ? 'Sent without broker acknowledgement. Subscriber receipt is unknown.'
          : 'The broker acknowledged the publish. Subscriber receipt is unknown.'}</p>}
    </section>}
  </>;
}
