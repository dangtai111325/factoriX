import React, { useId } from 'react';
import { PROTOCOL_PREREQUISITES } from './prerequisites';
import {
  AdvancedDetails,
  FieldError,
  FieldHint,
  FieldLabel,
  PrerequisiteBox,
  SectionTitle,
  TypeableInput,
  TypeableSelect,
  type ProtocolFieldsProps,
} from './ProtocolFieldsUi';

const EQUIPMENT_TYPES: Array<[string, string]> = [
  ['CP', 'CP'],
  ['CJ', 'CJ'],
  ['CS', 'CS'],
  ['NJ', 'NJ'],
  ['NX', 'NX'],
];
const TRANSPORTS: Array<[string, string]> = [['tcp', 'TCP'], ['udp', 'UDP (unicast)']];

export const OmronFinsConnectionFields: React.FC<ProtocolFieldsProps> = ({ values, errors, setField }) => {
  const uid = useId();
  const id = (name: string) => `${uid}-fins-${name}`;
  return (
    <div className="p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] space-y-3">
      <PrerequisiteBox items={PROTOCOL_PREREQUISITES.omron_fins || []} />
      <SectionTitle>Basic</SectionTitle>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2">
          <FieldLabel htmlFor={id('host')}>PLC IP / Host*</FieldLabel>
          <TypeableInput id={id('host')} value={values.host || ''} onChange={(value) => setField('host', value)} placeholder="192.168.10.50" />
          <FieldError errors={errors} name="host" />
        </div>
        <div>
          <FieldLabel htmlFor={id('port')}>{values.transport === 'udp' ? 'UDP' : 'TCP'} port*</FieldLabel>
          <TypeableInput id={id('port')} type="number" min={1} max={65535} value={values.port || ''} onChange={(value) => setField('port', value)} />
          <FieldError errors={errors} name="port" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('equipment')}>Equipment type*</FieldLabel>
          <TypeableSelect id={id('equipment')} value={values.equipment_type || 'CP'} onChange={(value) => setField('equipment_type', value)} options={EQUIPMENT_TYPES} />
          <FieldError errors={errors} name="equipment_type" />
        </div>
        <div>
          <FieldLabel htmlFor={id('timeout')}>Timeout (ms)*</FieldLabel>
          <TypeableInput id={id('timeout')} type="number" min={200} max={30000} value={values.timeout_ms || ''} onChange={(value) => setField('timeout_ms', value)} />
          <FieldError errors={errors} name="timeout_ms" />
        </div>
      </div>
      <AdvancedDetails hint="TCP negotiates node numbers. UDP has no handshake; set the nodes explicitly if the PLC mapping differs from the IPv4 host octets.">
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('transport')}>Transport</FieldLabel>
            <TypeableSelect id={id('transport')} value={values.transport || 'tcp'} onChange={(value) => setField('transport', value)} options={TRANSPORTS} />
            {values.transport === 'udp' && <FieldHint>Requires an explicit UDP endpoint in the Collector allowlist.</FieldHint>}
            <FieldError errors={errors} name="transport" />
          </div>
          <div>
            <FieldLabel htmlFor={id('local_node')}>Local FINS node (auto)</FieldLabel>
            <TypeableInput id={id('local_node')} type="number" min={0} max={254} value={values.local_node || ''} onChange={(value) => setField('local_node', value)} placeholder="Auto" />
            <FieldError errors={errors} name="local_node" />
          </div>
          <div>
            <FieldLabel htmlFor={id('target_node')}>Target FINS node (auto)</FieldLabel>
            <TypeableInput id={id('target_node')} type="number" min={0} max={254} value={values.target_node || ''} onChange={(value) => setField('target_node', value)} placeholder="Auto / configured" />
            <FieldError errors={errors} name="target_node" />
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('network_no')}>Network number</FieldLabel>
            <TypeableInput id={id('network_no')} type="number" min={0} max={127} value={values.network_no || ''} onChange={(value) => setField('network_no', value)} />
            <FieldError errors={errors} name="network_no" />
          </div>
          <div>
            <FieldLabel htmlFor={id('unit_no')}>Unit number</FieldLabel>
            <TypeableInput id={id('unit_no')} type="number" min={0} max={255} value={values.unit_no || ''} onChange={(value) => setField('unit_no', value)} />
            <FieldError errors={errors} name="unit_no" />
          </div>
          <div>
            <FieldLabel htmlFor={id('packet')}>Max packet bytes</FieldLabel>
            <TypeableInput id={id('packet')} type="number" min={16} max={998} value={values.max_packet_bytes || ''} onChange={(value) => setField('max_packet_bytes', value)} />
            <FieldHint>Conservative default 64.</FieldHint>
            <FieldError errors={errors} name="max_packet_bytes" />
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('retries')}>Retries</FieldLabel>
            <TypeableInput id={id('retries')} type="number" min={0} max={5} value={values.retries || ''} onChange={(value) => setField('retries', value)} />
            <FieldError errors={errors} name="retries" />
          </div>
        </div>
      </AdvancedDetails>
    </div>
  );
};
