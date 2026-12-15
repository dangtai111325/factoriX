import React from 'react';
import { CircleHelp } from 'lucide-react';
import type { ConnectorType } from '../../lib/protocols';
import { PROTOCOL_LABEL } from '../../lib/protocols';
import type { ProtocolType } from '../../types';
import { PROTOCOL_GROUPS, connectorCapabilityLabels, connectorMap, connectorModeLabel } from './protocolCatalog';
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
  const connectors = connectorMap(connectorTypes);
  const groups = PROTOCOL_GROUPS.map((group) => ({
    ...group,
    protocols: group.protocols.filter((protocol) => !allowedProtocols || allowedProtocols.includes(protocol)),
  })).filter((group) => group.protocols.length > 0);

  return (
    <fieldset>
      <legend className="block text-xs font-bold text-[#475569] mb-1.5 uppercase tracking-wider">Protocol</legend>
      <div className="space-y-3">
        {groups.map((group) => (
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
                        <span className="block text-[10px] font-normal text-[#64748B] leading-snug mt-0.5">{connector.help_text}</span>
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
                          {capabilities.map((capability) => (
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
