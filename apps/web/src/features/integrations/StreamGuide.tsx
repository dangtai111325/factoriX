import React, { useState } from 'react';
import { Copy } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';

export function streamExample(host: string) {
  return [
    'import asyncio, json, os',
    'from websockets.asyncio.client import connect',
    '',
    'async def main():',
    '    async with connect(',
    '        "wss://' + host + '/api/integration/v1/stream",',
    '        additional_headers={"Authorization": "Bearer " + os.environ["FACTORIX_API_KEY"]},',
    '    ) as ws:',
    '        await ws.send(json.dumps({',
    '            "action": "subscribe", "request_id": "c1",',
    '            "point_ids": ["REPLACE_POINT_ID"], "min_interval_ms": 1000',
    '        }))',
    '        async for frame in ws:',
    '            print(frame)',
    '',
    'asyncio.run(main())',
  ].join('\n');
}

export function StreamGuide({ limits }: { limits: Record<string, number> }) {
  const [status, setStatus] = useState('');
  const example = streamExample(window.location.host);
  async function copy() {
    try { await navigator.clipboard.writeText(example); setStatus('Example copied.'); }
    catch { setStatus('Copy the example from the code block.'); }
  }
  return <Card title="WebSocket stream" subtitle="Connect from an authorized client with a Bearer header.">
    <div className="space-y-2 text-[13px] text-fx-body">
      <p>Browser WebSocket connections cannot set the Authorization header. Use a client that supports headers and store the application key in its secret store.</p>
      <p>Up to {limits.stream_points} unique points · {limits.stream_groups} subscription groups ·
        {' '}{limits.stream_points_per_group} points per group · interval {limits.stream_min_interval_ms}–{limits.stream_max_interval_ms} ms.</p>
      <p>Subscribe with canonical point IDs. Snapshot and delta frames include a subscription ID and sequence. Send ping for a heartbeat, or unsubscribe with the request ID and subscription ID.</p>
      <p className="text-xs text-fx-muted">Python example using the websockets asyncio client. Replace the point ID and set FACTORIX_API_KEY in the client environment.</p>
      <pre className="max-h-80 overflow-auto rounded-control bg-fx-app-bg p-3 text-xs">{example}</pre>
      <Button size="sm" variant="outline" icon={<Copy size={14} />} onClick={() => void copy()}>Copy example</Button>
      {status && <p role="status">{status}</p>}
    </div>
  </Card>;
}
