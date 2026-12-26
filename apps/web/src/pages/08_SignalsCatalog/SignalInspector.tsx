import { useNavigate } from 'react-router-dom';
import React, { useState } from 'react';
import { SourceInspector } from '../../features/dataSources/SourceInspector';
import { SourceActions } from '../../features/integrations/SourceActions';
import { useIntegrationManagement } from '../../features/integrations/useIntegrationManagement';
import {
  X,
  Edit2,
  Trash2,
  Radio,
  Clock,
  Network,
  Server,
  Code2,
  CheckCircle2,
  AlertTriangle,
  Play,
  Square,
  LineChart,
} from 'lucide-react';
import { SignalItem } from '../../types';
import { Button } from '../../components/common/Button';
import { StatusBadge } from '../../components/common/StatusBadge';
import { DELAYED_HINT, QUALITY_HINT, QUALITY_LABEL, delayLabel, formatCurrentSignalValue, formatTimestamp, isDimmedValue, normalizeQuality, serverStaleAfterMs, timeAgo } from '../../lib/format';
import { historianLinkForSignal } from './historianLink';
import { collectorSiteLabel } from '../05_Connections/collectorName';

interface SignalInspectorProps {
  signal: SignalItem | null;
  isOpen: boolean;
  onClose: () => void;
  onEdit?: (signal: SignalItem) => void;
  onToggleEnabled?: (signal: SignalItem) => void;
  onDelete?: (signal: SignalItem) => void;
  onOpenHistorian?: (signal: SignalItem) => void;
  /** True while an enable / disable request runs (the button is disabled). */
  togglePending?: boolean;
  resourceName?: string;
  connectionName?: string;
  edgeName?: string;
}

export const SignalInspector: React.FC<SignalInspectorProps> = ({
  signal,
  isOpen,
  onClose,
  onEdit,
  onToggleEnabled,
  onDelete,
  onOpenHistorian,
  togglePending = false,
  resourceName,
  connectionName,
  edgeName,
}) => {
  const [inspectId, setInspectId] = useState<string | null>(null);
  const integration = useIntegrationManagement();
  const navigate = useNavigate();
  if (!isOpen || !signal) return null;

  const isEnabled = signal.enabled !== false;
  const quality = !isEnabled ? 'DISABLED' : normalizeQuality(signal.quality);
  const formattedVal = formatCurrentSignalValue(signal.value, quality);
  // Threshold evaluated by the server (signal interval, falling back to the job interval).
  const staleSec = Math.round(serverStaleAfterMs(signal.staleAfterMs) / 1000);
  const lastRead = signal.lastAcquiredAt || signal.receivedTime || signal.lastUpdated;
  const lastChange = signal.lastValueChangedAt;
  const delayed = delayLabel(signal.freshness, lastRead, signal.deliveryLagMs);
  const openHistorian = () => (onOpenHistorian ? onOpenHistorian(signal) : window.location.assign(historianLinkForSignal(signal.id)));

  return (
    <aside
      role="dialog"
      aria-modal="false"
      aria-label={`Signal ${signal.key || signal.name}`}
      style={{ top: 'var(--fx-topbar-height)' }}
      className="fixed bottom-0 right-0 w-full sm:w-96 bg-white border-l border-slate-200 shadow-xl z-20 flex flex-col justify-between"
    >
      <div className="min-h-0 flex-1 overflow-y-auto [overflow-wrap:anywhere]">
        <div className="p-4 border-b border-slate-100 flex items-center justify-between">
          <div className="flex items-center gap-2 min-w-0">
            <Radio className="w-4 h-4 text-blue-600 shrink-0" />
            <h3 className="text-[14px] font-bold text-[#111B37] min-w-0">
              {signal.displayName || signal.name || signal.key}
            </h3>
            {signal.readOnly && (
              <span className="shrink-0 px-1.5 py-0.5 rounded bg-slate-100 text-[10px] font-semibold text-slate-600 whitespace-nowrap">
                Read-only
              </span>
            )}
          </div>
          <button
            onClick={onClose}
            className="shrink-0 p-1 rounded text-slate-400 hover:text-slate-600 hover:bg-slate-100"
            aria-label="Close"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2 p-3">
          {signal.resourceId && <Button type="button" size="sm" variant="outline" icon={<Network size={14} />}
            onClick={() => navigate('/factory/graph?pointId=' + encodeURIComponent(signal.id))}>View in graph</Button>}
          <Button type="button" size="sm" variant="outline" onClick={() => setInspectId(signal.id)}>Data Inspector</Button>
          {!integration.loading && !integration.error && integration.capabilities.includes('outputs.manage') &&
            <SourceActions key={signal.id} signalId={signal.id} canViewApi canCreateOutput />}
        </div>
        {inspectId === signal.id && <SourceInspector pointId={signal.id} onClose={()=>setInspectId(null)}/>}
        {/* Live Value & Quality Card */}
        <div className="p-4 bg-slate-50 border-b border-slate-100 space-y-3">
          <div className="flex items-start justify-between">
            <div>
              <div className={`text-[28px] font-extrabold tabular-nums ${isDimmedValue(quality, signal.freshness) ? 'text-slate-400' : 'text-[#111B37]'}`}>
                {formattedVal}
              </div>
              {delayed && (
                <div className="text-[11px] font-semibold text-amber-700" title={DELAYED_HINT}>
                  {delayed}
                </div>
              )}
              <div className="text-[11px] text-[#657794] mt-0.5" title={formatTimestamp(lastRead)}>
                Last read {timeAgo(lastRead)}
              </div>
              <div className="text-[11px] text-[#657794]" title={formatTimestamp(lastChange)}>
                Last change {lastChange ? timeAgo(lastChange) : '—'}
              </div>
            </div>
            <div className="flex flex-col items-end gap-2">
              <StatusBadge status={quality} />
              <button
                type="button"
                onClick={openHistorian}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-bold text-[#EF1B24] bg-white border border-[#FAC6C9] hover:bg-[#FEF2F2] transition-colors shadow-2xs cursor-pointer"
                title="Open this signal in Historian & Storage trend workspace"
              >
                <LineChart className="w-3.5 h-3.5 text-[#EF1B24]" />
                Open in Historian
              </button>
            </div>
          </div>

          {/* Quality Reason */}
          <div className="text-[11px] text-[#657794] bg-white p-2.5 rounded border border-slate-200">
            <span className="font-semibold text-slate-700">Quality: </span>
            <span className="font-semibold text-slate-700">{QUALITY_LABEL[quality]}</span>
            {signal.reasonCode ? <span className="font-mono"> · {signal.reasonCode}</span> : null}
            {' — '}
            {quality === 'GOOD' && delayed
              ? DELAYED_HINT
              : quality === 'GOOD'
              ? 'Value read successfully within the expected interval.'
              : quality === 'STALE'
              ? `No new read from the source within ${staleSec} s; the last value is shown.`
              : quality === 'UNCERTAIN' && signal.reasonCode === 'UNVERIFIED_AFTER_RESTART'
              ? 'Restored from historian after restart; waiting for the first fresh acquisition.'
              : quality === 'UNCERTAIN'
              ? 'The source or the collector flagged this value as uncertain.'
              : quality === 'BAD'
              ? 'The last read failed or could not be decoded.'
              : quality === 'DISABLED'
              ? 'Collection is disabled for this signal.'
              : quality === 'PAUSED' || quality === 'NO_CONNECTION'
              ? QUALITY_HINT[quality]
              : 'No sample received yet.'}
          </div>
        </div>

        {/* Details List */}
        <div className="p-4 space-y-4 text-[12px]">
          {/* Resource & Location */}
          <div className="space-y-1.5">
            <div className="text-[11px] font-bold uppercase text-[#657794] tracking-wider">
              Location
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <span className="text-[#657794]">Resource:</span>
              <span className="font-semibold text-[#111B37]">{resourceName || signal.resourcePath || '—'}</span>
            </div>
          </div>

          {/* Source Binding */}
          <div className="space-y-1.5">
            <div className="text-[11px] font-bold uppercase text-[#657794] tracking-wider">
              Source
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <span className="text-[#657794]">Connection:</span>
              <span className="font-medium text-[#111B37]">{connectionName || '—'}</span>
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <span className="text-[#657794]">Address:</span>
              <span className="font-mono text-[#111B37] text-[11px] break-all text-right max-w-[220px]" title={signal.bindingAddress}>
                {signal.bindingAddress || '—'}
              </span>
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <span className="text-[#657794]">Collected by:</span>
              <span className="font-medium text-[#111B37] text-right">
                {signal.readOnly
                  ? `Edge collector · ${signal.originLabel || edgeName || 'Edge installation'}`
                  : edgeName
                    ? `Built-in collector · ${collectorSiteLabel(edgeName)}`
                    : '—'}
              </span>
            </div>
            {signal.readOnly && signal.originInstallationId && (
              <div className="flex justify-between py-1 border-b border-slate-100 gap-2">
                <span className="text-[#657794] shrink-0">Origin installation:</span>
                <span className="font-mono text-[11px] text-[#111B37] break-all text-right">{signal.originInstallationId}</span>
              </div>
            )}
            {signal.readOnly && signal.linkStatus && (
              <div className="flex justify-between py-1 border-b border-slate-100">
                <span className="text-[#657794]">Edge link:</span>
                <span className="font-semibold text-[#111B37]">{signal.linkStatus}</span>
              </div>
            )}
          </div>

          {/* Configuration */}
          <div className="space-y-1.5">
            <div className="text-[11px] font-bold uppercase text-[#657794] tracking-wider">
              Configuration
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <span className="text-[#657794]">Data type:</span>
              <span className="font-semibold text-[#111B37] capitalize">{signal.data_type || signal.dataType || '—'}</span>
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <span className="text-[#657794]">Unit:</span>
              <span className="font-medium text-[#111B37]">{signal.unit || '—'}</span>
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <span className="text-[#657794]">Stale after:</span>
              <span className="font-medium text-[#111B37]">{staleSec} s</span>
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100 gap-2">
              <span className="text-[#657794]">Raw history:</span>
              <span className="font-medium text-[#111B37] text-right">
                {signal.readOnly
                  ? 'Managed on origin Edge (read-only)'
                  : signal.rawInherit === false
                    ? 'Off — no new Raw history'
                    : 'Inherited (follows installation Raw policy)'}
              </span>
            </div>
            {!signal.readOnly && signal.rawInherit === false && (
              <p className="text-[10px] text-amber-700">
                Existing Raw history is kept; Live values, data models and Managed recording continue. Raw Historian/Dashboard views may show a gap while off.
              </p>
            )}
            {signal.description && (
              <div className="pt-1">
                <span className="text-[#657794] block text-[11px] mb-1">Description:</span>
                <p className="text-[#111B37] bg-slate-50 p-2 rounded border border-slate-200">
                  {signal.description}
                </p>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Bottom Actions Bar (TC-UI-SG-10..12) */}
      {(onEdit || onToggleEnabled || onDelete) && !signal.readOnly ? (
        <div className="p-4 border-t border-slate-200 bg-slate-50 flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            {onEdit && (
              <Button variant="outline" size="sm" onClick={() => onEdit(signal)}>
                <Edit2 className="w-3.5 h-3.5 mr-1.5" />
                Edit
              </Button>
            )}
          </div>

          <div className="flex items-center gap-2">
            {onToggleEnabled && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => onToggleEnabled(signal)}
                disabled={togglePending}
              >
                {togglePending ? (isEnabled ? 'Disabling…' : 'Enabling…') : isEnabled ? 'Disable…' : 'Enable'}
              </Button>
            )}

            {onDelete && (
              <Button
                variant="danger"
                size="sm"
                onClick={() => onDelete(signal)}
              >
                <Trash2 className="w-3.5 h-3.5 mr-1.5" />
                Delete
              </Button>
            )}
          </div>
        </div>
      ) : (
        <div className="p-4 border-t border-slate-200 bg-slate-50 text-[11px] text-[#64748B]">
          {signal.readOnly
            ? `Read-only mirrored Edge signal${signal.originLabel || edgeName ? ` from ${signal.originLabel || edgeName}` : ''}${signal.linkStatus ? ` (${signal.linkStatus})` : ''}. Manage signal definitions on the origin Edge installation.`
            : 'Read-only installation mode. Signal definitions are managed on the Edge/collector installation.'}
        </div>
      )}
    </aside>
  );
};
