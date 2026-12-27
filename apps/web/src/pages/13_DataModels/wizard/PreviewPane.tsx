// Right pane of the body builder: the exact output JSON, re-evaluated every sample_ms while editing.
import React, { useState } from 'react';
import { AlertTriangle, Pause, Play, RefreshCw } from 'lucide-react';
import type { FieldError, PreviewResult } from '../types';
import type { CatalogIndex } from '../rules';
import { CopyButton, JsonBlock, QualityChip, sampleLabel, timeAgo, useNow } from '../ui';
import { downloadText, formatJsonText } from '../json';
import { needsReview, PreviewFields } from './PreviewFields';

interface Props {
  result: PreviewResult | null;
  index?: CatalogIndex | null;
  schema?: string | null;
  error: string | null;
  running: boolean;
  unsupported: boolean;
  paused: boolean;
  onPause: (paused: boolean) => void;
  onRefresh: () => void;
  sampleMs: number;
  /** Issues that could not be attached to a row (shown here). */
  errors: FieldError[];
  onJump: (path: string, nodeId?: string) => void;
  emptyBody: boolean;
}

export const PreviewPane: React.FC<Props> = ({ result, index, schema, error, running, unsupported, paused, onPause, onRefresh, sampleMs, errors, onJump, emptyBody }) => {
  const [mode, setMode] = useState<'fields' | 'pretty' | 'compact' | 'schema'>('fields');
  const showSchema = mode === 'schema' && schema !== undefined;
  const pretty = mode !== 'compact';
  const fields = result?.fields ?? [];
  const now = useNow(1000);
  const body = result?.body ?? null;
  const invalid = error || result?.errors.some(e => e.severity !== 'warning') || fields.some(f => f.typeIssue || f.error);
  const review = fields.some(needsReview);
  const copyText = showSchema ? schema : body && !invalid ? body : null;
  const formatted = React.useMemo(() => copyText ? formatJsonText(copyText, pretty) : null, [copyText, pretty]);
  const formats = [['fields', 'Fields'], ['pretty', 'JSON'], ['compact', 'Compact'], ['schema', 'Schema']] as const;
  return (
    <div className="flex flex-col min-h-0 h-full">
      <div className="flex flex-wrap items-center gap-1.5 mb-2">
        <h3 className="text-[13px] font-bold text-[#111B37] mr-auto">Live preview</h3>
        <div role="group" aria-label="Format" className="inline-flex rounded-md border border-[#D4DFEC] overflow-hidden text-[11px] font-semibold">
          {formats.filter(([value]) => value !== 'schema' || schema !== undefined).map(([value, label]) => (
            <button key={value} type="button" aria-pressed={mode === value}
              onClick={() => setMode(value)}
              className={`px-2 h-7 ${mode === value ? 'bg-[#111B37] text-white' : 'bg-white text-[#334568]'}`}>
              {label}
            </button>
          ))}
        </div>
        <CopyButton key={showSchema ? 'schema' : 'body'} label={showSchema ? 'Copy schema' : review && !invalid ? 'Copy sample' : 'Copy JSON'}
          text={formatted} />
        {showSchema && formatted && (
          <button type="button" className="text-[11px] font-semibold text-blue-800 underline"
            onClick={() => downloadText('model-output.schema.json', formatted)}>
            Download schema
          </button>
        )}
        <button
          type="button"
          onClick={() => onPause(!paused)}
          aria-label={paused ? 'Resume live preview' : 'Pause live preview'}
          title={paused ? 'Resume live preview' : 'Pause live preview'}
          className="w-7 h-7 inline-flex items-center justify-center rounded-md border border-[#D4DFEC] bg-white text-[#334568] hover:bg-[#F1F5FA]"
        >
          {paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
        </button>
        <button
          type="button"
          onClick={onRefresh}
          disabled={running || emptyBody || unsupported}
          aria-label="Evaluate now"
          title="Evaluate now"
          className="w-7 h-7 inline-flex items-center justify-center rounded-md border border-[#D4DFEC] bg-white text-[#334568] hover:bg-[#F1F5FA]"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${running ? 'animate-spin' : ''}`} />
        </button>
      </div>
      {result?.quality && result.quality.status !== 'good' && (
        <div className="mb-1.5">
          <QualityChip quality={result.quality} />
        </div>
      )}
      <p className="text-[11px] text-[#657794] mb-2" aria-live="polite">
        {unsupported
          ? 'This server version does not support live preview.'
          : paused
          ? 'Preview paused. Select Evaluate now to check once.'
          : `Preview refreshes every ${sampleLabel(Math.max(1000, sampleMs))}${result?.sampledAt ? ` · Last sample ${timeAgo(result.sampledAt, now)}` : ''}.`}
      </p>
      {error && (
        <p role="alert" className="mb-2 text-[11px] text-red-800 bg-red-50 border border-red-200 rounded-lg px-2.5 py-1.5">
          {error}
        </p>
      )}
      {!showSchema && review && !invalid && (
        <p className="mb-2 text-xs text-amber-900">This sample includes missing or unreliable readings. Select Fields to review them before sharing.</p>
      )}
      <div className={`flex-1 overflow-auto rounded-xl border border-slate-200 bg-[#FBFCFE] p-3 ${emptyBody ? 'min-h-16' : 'min-h-[200px]'}`}>
        {showSchema ? (
          <>
            <p className="mb-2 text-xs text-slate-700">
              JSON Schema 2020-12 for this draft. All keys are required. Fields can be null when data is missing.
              Auto and JSON allow any type. Choose a specific output type if other systems expect a fixed format.
            </p>
            {formatted ? (
              <pre className="font-mono text-[11px] whitespace-pre-wrap break-all" aria-label="Draft output schema">{formatted}</pre>
            ) : <p className="text-xs text-amber-900">Correct the body definition to generate the schema.</p>}
          </>
        ) : mode === 'fields' && fields.length ? (
          <PreviewFields fields={fields} index={index} onJump={onJump} />
        ) : <JsonBlock
          text={body}
          pretty={pretty}
          ariaLabel="Preview body"
          placeholder={emptyBody ? 'Add a field to preview the model output.' : running ? 'Evaluating…' : 'No preview yet.'}
        />}
      </div>
      {errors.length > 0 && (
        <div className="mt-2 max-h-40 overflow-y-auto rounded-lg border border-red-200 bg-red-50 px-2.5 py-2 space-y-1" aria-label="Field errors">
          {errors.map((e, i) => (
            <button
              key={i}
              type="button"
              onClick={() => onJump(e.path, e.nodeId)}
              className={`w-full text-left flex items-start gap-1.5 text-[11px] ${e.severity === 'warning' ? 'text-amber-800' : 'text-red-800'} hover:underline`}
            >
              <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-px" />
              <span>
                {e.path && <span className="font-mono font-semibold">{e.path} </span>}
                {e.message}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
};
