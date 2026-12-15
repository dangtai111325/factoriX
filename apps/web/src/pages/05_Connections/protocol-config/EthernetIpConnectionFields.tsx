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

const TARGET_PROFILES: Array<[string, string]> = [['logix', 'Logix (symbolic tags)'], ['generic_cip', 'Generic CIP (object attributes)']];
const MODES: Array<[string, string]> = [['explicit', 'Explicit messaging (CIP)']];

export const EthernetIpConnectionFields: React.FC<ProtocolFieldsProps> = ({ values, errors, setField }) => {
  const uid = useId();
  const id = (name: string) => `${uid}-eip-${name}`;
  return (
    <div className="p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] space-y-3">
      <PrerequisiteBox items={PROTOCOL_PREREQUISITES.ethernet_ip || []} />
      <SectionTitle>Basic</SectionTitle>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2">
          <FieldLabel htmlFor={id('host')}>PLC IP / Host*</FieldLabel>
          <TypeableInput id={id('host')} value={values.host || ''} onChange={(value) => setField('host', value)} placeholder="192.168.10.40" />
          <FieldError errors={errors} name="host" />
        </div>
        <div>
          <FieldLabel htmlFor={id('port')}>TCP port*</FieldLabel>
          <TypeableInput id={id('port')} type="number" min={1} max={65535} value={values.port || ''} onChange={(value) => setField('port', value)} />
          <FieldHint>Explicit messaging is TCP 44818.</FieldHint>
          <FieldError errors={errors} name="port" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('timeout')}>Timeout (ms)*</FieldLabel>
          <TypeableInput id={id('timeout')} type="number" min={200} max={30000} value={values.timeout_ms || ''} onChange={(value) => setField('timeout_ms', value)} />
          <FieldError errors={errors} name="timeout_ms" />
        </div>
      </div>
      <AdvancedDetails hint="Direct Ethernet controllers usually need no backplane route. Fill route path or CPU slot only when your controller requires a route, and keep them in agreement.">
        <div className="grid grid-cols-2 gap-3">
          <div>
            <FieldLabel htmlFor={id('profile')}>Target profile</FieldLabel>
            <TypeableSelect id={id('profile')} value={values.target_profile || 'logix'} onChange={(value) => setField('target_profile', value)} options={TARGET_PROFILES} />
            <FieldError errors={errors} name="target_profile" />
          </div>
          <div>
            <FieldLabel htmlFor={id('mode')}>Mode</FieldLabel>
            <TypeableSelect id={id('mode')} value={values.mode || 'explicit'} onChange={(value) => setField('mode', value)} options={MODES} />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <FieldLabel htmlFor={id('route')}>Route path (optional)</FieldLabel>
            <TypeableInput id={id('route')} value={values.route_path || ''} onChange={(value) => setField('route_path', value)} placeholder="e.g. 1,0" />
            <FieldError errors={errors} name="route_path" />
          </div>
          <div>
            <FieldLabel htmlFor={id('cpu_slot')}>CPU slot (optional)</FieldLabel>
            <TypeableInput id={id('cpu_slot')} type="number" min={0} max={16} value={values.cpu_slot || ''} onChange={(value) => setField('cpu_slot', value)} placeholder="Model-specific" />
            <FieldError errors={errors} name="cpu_slot" />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <FieldLabel htmlFor={id('packet')}>Max packet bytes</FieldLabel>
            <TypeableInput id={id('packet')} type="number" min={64} max={4000} value={values.max_packet_bytes || ''} onChange={(value) => setField('max_packet_bytes', value)} />
            <FieldError errors={errors} name="max_packet_bytes" />
          </div>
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
