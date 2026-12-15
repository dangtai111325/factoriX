import React, { useEffect, useRef, useState } from 'react';
import { CircleHelp } from 'lucide-react';
import type { ConnectorType } from '../../lib/protocols';
import { PROTOCOL_LABEL } from '../../lib/protocols';
import type { ProtocolType } from '../../types';
import { PROTOCOL_GROUPS, connectorCapabilityLabels, connectorMap, connectorModeLabel, matchesProtocolSearch, type ProtocolCategory } from './protocolCatalog';
import { ProtocolIcon } from './protocolVisuals';
import { PROTOCOL_PREREQUISITES } from './protocol-config/prerequisites';

interface ProtocolPickerProps {
  value: ProtocolType;
  onSelect: (protocol: ProtocolType) => void;
  connectorTypes: ConnectorType[];
  allowedProtocols?: ProtocolType[];
}

/** Grouped protocol selector (protocol.md §12.2) driven by the backend connector catalog. */
export const ProtocolPicker: React.FC<ProtocolPickerProps> = ({ value, onSelect, connectorTypes, allowedProtocols }) => {
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { input.current?.focus(); }, []);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<ProtocolCategory | 'all'>('all');
  const connectors = connectorMap(connectorTypes);
  const groups = PROTOCOL_GROUPS.map((group) => ({
    ...group,
    protocols: group.protocols.filter((protocol) => !allowedProtocols || allowedProtocols.includes(protocol)),
  })).filter((group) => group.protocols.length > 0);

  const shortLabels: Record<ProtocolCategory, string> = { industrial_plc: 'PLC', automation_bms: 'Automation', messaging_iot: 'Messaging', web_api: 'Web / API', database: 'Database' };
  const matching = groups.map((group) => ({ ...group, protocols: group.protocols.filter((protocol) => matchesProtocolSearch(protocol, query, connectors.get(protocol))) }));
  const visible = matching.filter((group) => group.protocols.length && (category === 'all' || category === group.category));

  return (
    <fieldset>
      <legend className="block text-xs font-bold text-[#475569] mb-1.5 uppercase tracking-wider">Protocol</legend>
      <input ref={input} type="search" aria-label="Search protocols or vendors" placeholder="Search protocols or vendors…" value={query} onChange={(event) => { setQuery(event.target.value); if (event.target.value.trim()) setCategory('all'); }} className="mb-3 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus-visible:ring-2 focus-visible:ring-blue-500" />
      <div aria-label="Protocol categories" role="group" className="mb-3 flex gap-1 overflow-x-auto whitespace-nowrap rounded-xl bg-slate-100 p-1">
        {([{ category: 'all' as const, title: 'All', count: matching.reduce((sum, group) => sum + group.protocols.length, 0) }, ...matching.map((group) => ({ category: group.category, title: shortLabels[group.category], count: group.protocols.length }))]).map((group) => (
          <button key={group.category} type="button" aria-pressed={category === group.category} onClick={() => setCategory(group.category)} className={`shrink-0 rounded-lg px-2.5 py-1.5 text-xs font-semibold ${category === group.category ? 'bg-white text-[#0B2545] shadow-sm' : 'text-slate-600 hover:bg-white/60'}`}>
            {group.title} ({group.count})
          </button>
        ))}
      </div>
      {!visible.length && <p role="status" className="rounded-xl border border-dashed border-slate-300 p-6 text-center text-sm text-slate-600">No matching protocols. Try another name or choose All.</p>}
      <div className="space-y-3">
        {visible.map((group) => (
          <div key={group.category}>
            <div className="text-[10px] font-bold uppercase tracking-wider text-[#64748B] mb-1.5">{group.title}</div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              {group.protocols.map((protocol) => {
                const connector = connectors.get(protocol);
                const active = value === protocol;
                const mode = connector ? connectorModeLabel(connector) : '';
                const capabilities = connector ? connectorCapabilityLabels(connector) : [];
                const prerequisites = PROTOCOL_PREREQUISITES[protocol] || [];
                const help = [connector?.help_text, ...prerequisites].filter(Boolean).join(' ');
                return (
                  <button
                    key={protocol}
                    type="button"
                    aria-pressed={active}
                    onClick={() => onSelect(protocol)}
                    title={help || undefined}
                    className={`p-3 rounded-xl border text-left transition-all flex items-start gap-2 ${
                      active
                        ? 'border-[#134074] bg-[#EFF6FF] text-[#134074] font-bold shadow-sm'
                        : 'border-[#CBD5E1] bg-white text-[#475569] hover:border-[#134074]'
                    }`}
                  >
                    <ProtocolIcon protocol={protocol} className="w-4 h-4 mt-0.5 shrink-0" />
                    <span className="min-w-0 flex-1">
                      <span className="flex items-start justify-between gap-1.5">
                        <span className="text-xs font-bold leading-tight">{connector?.label || PROTOCOL_LABEL[protocol]}</span>
                        <span className="shrink-0 text-[#64748B]" title={help || undefined}>
                          <CircleHelp className="w-3.5 h-3.5" aria-hidden="true" />
                        </span>
                      </span>
                      {connector?.help_text && (
                        <span className="block text-[10px] font-normal text-[#64748B] leading-snug mt-0.5 line-clamp-2">{connector.help_text}</span>
                      )}
                      {connector && (
                        <span className="flex flex-wrap gap-1 mt-1.5">
                          <span className="inline-flex items-center rounded px-1.5 py-0.5 bg-[#F1F5F9] text-[#475569] text-[9px] font-bold uppercase tracking-wide">
                            {connector.transport}
                          </span>
                          <span className="inline-flex items-center rounded px-1.5 py-0.5 bg-[#F1F5F9] text-[#475569] text-[9px] font-bold uppercase tracking-wide">
                            {mode}
                          </span>
                          {connector.default_port != null && (
                            <span className="inline-flex items-center rounded px-1.5 py-0.5 bg-[#F1F5F9] text-[#475569] text-[9px] font-bold uppercase tracking-wide">
                              Port {connector.default_port}
                            </span>
                          )}
                          {capabilities.filter((capability) => capability !== 'Batch read').map((capability) => (
                            <span
                              key={capability}
                              className="inline-flex items-center rounded px-1.5 py-0.5 bg-[#EFF6FF] text-[#134074] text-[9px] font-bold uppercase tracking-wide"
                            >
                              {capability}
                            </span>
                          ))}
                        </span>
                      )}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </fieldset>
  );
};
