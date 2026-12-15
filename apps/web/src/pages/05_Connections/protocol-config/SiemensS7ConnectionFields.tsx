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

const S7_FAMILIES: Array<[string, string]> = [
  ['S7-1200', 'S7-1200'],
  ['S7-1500', 'S7-1500'],
  ['S7-300', 'S7-300'],
  ['S7-400', 'S7-400'],
];
const CONNECTION_TYPES: Array<[string, string]> = [
  ['PG', 'PG (programming device)'],
  ['OP', 'OP (operator panel)'],
  ['S7_BASIC', 'S7 Basic'],
];

export const SiemensS7ConnectionFields: React.FC<ProtocolFieldsProps> = ({ values, errors, setField }) => {
  const uid = useId();
  const id = (name: string) => `${uid}-s7-${name}`;
  return (
    <div className="p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] space-y-3">
      <PrerequisiteBox items={PROTOCOL_PREREQUISITES.siemens_s7 || []} />
      <SectionTitle>Basic</SectionTitle>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2">
          <FieldLabel htmlFor={id('host')}>PLC IP / Host*</FieldLabel>
          <TypeableInput id={id('host')} value={values.host || ''} onChange={(value) => setField('host', value)} placeholder="192.168.10.20" />
          <FieldError errors={errors} name="host" />
        </div>
        <div>
          <FieldLabel htmlFor={id('port')}>TCP port*</FieldLabel>
          <TypeableInput id={id('port')} type="number" min={1} max={65535} value={values.port || ''} onChange={(value) => setField('port', value)} />
          <FieldError errors={errors} name="port" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('family')}>PLC family*</FieldLabel>
          <TypeableSelect id={id('family')} value={values.plc_family || 'S7-1200'} onChange={(value) => setField('plc_family', value)} options={S7_FAMILIES} />
          <FieldError errors={errors} name="plc_family" />
        </div>
        <div>
          <FieldLabel htmlFor={id('rack')}>Rack*</FieldLabel>
          <TypeableInput id={id('rack')} type="number" min={0} max={7} value={values.rack || ''} onChange={(value) => setField('rack', value)} />
          <FieldHint>CPU rack (0–7), not the TCP port.</FieldHint>
          <FieldError errors={errors} name="rack" />
        </div>
        <div>
          <FieldLabel htmlFor={id('slot')}>Slot*</FieldLabel>
          <TypeableInput id={id('slot')} type="number" min={0} max={31} value={values.slot || ''} onChange={(value) => setField('slot', value)} />
          <FieldHint>CPU slot (commonly 1 on S7-300/400).</FieldHint>
          <FieldError errors={errors} name="slot" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('timeout')}>Timeout (ms)*</FieldLabel>
          <TypeableInput id={id('timeout')} type="number" min={200} max={30000} value={values.timeout_ms || ''} onChange={(value) => setField('timeout_ms', value)} />
          <FieldError errors={errors} name="timeout_ms" />
        </div>
      </div>
      <AdvancedDetails hint="Classic S7 connection resource, PDU negotiation, retries and optional TSAP overrides.">
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('connection_type')}>Connection type</FieldLabel>
            <TypeableSelect id={id('connection_type')} value={values.connection_type || 'PG'} onChange={(value) => setField('connection_type', value)} options={CONNECTION_TYPES} />
            <FieldError errors={errors} name="connection_type" />
          </div>
          <div>
            <FieldLabel htmlFor={id('pdu')}>PDU size (bytes)</FieldLabel>
            <TypeableInput id={id('pdu')} type="number" min={240} max={960} value={values.pdu_size || ''} onChange={(value) => setField('pdu_size', value)} placeholder="Auto-negotiate" />
            <FieldError errors={errors} name="pdu_size" />
          </div>
          <div>
            <FieldLabel htmlFor={id('retries')}>Retries</FieldLabel>
            <TypeableInput id={id('retries')} type="number" min={0} max={5} value={values.retries || ''} onChange={(value) => setField('retries', value)} />
            <FieldError errors={errors} name="retries" />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <FieldLabel htmlFor={id('local_tsap')}>Local TSAP (optional)</FieldLabel>
            <TypeableInput id={id('local_tsap')} type="number" min={0} max={65535} value={values.local_tsap || ''} onChange={(value) => setField('local_tsap', value)} placeholder="Library default" />
            <FieldError errors={errors} name="local_tsap" />
          </div>
          <div>
            <FieldLabel htmlFor={id('remote_tsap')}>Remote TSAP (optional)</FieldLabel>
            <TypeableInput id={id('remote_tsap')} type="number" min={0} max={65535} value={values.remote_tsap || ''} onChange={(value) => setField('remote_tsap', value)} placeholder="Derived from type, rack and slot" />
            <FieldHint>Classic S7 derives this from connection type, rack and slot; nonstandard overrides are rejected.</FieldHint>
            <FieldError errors={errors} name="remote_tsap" />
          </div>
        </div>
      </AdvancedDetails>
    </div>
  );
};
