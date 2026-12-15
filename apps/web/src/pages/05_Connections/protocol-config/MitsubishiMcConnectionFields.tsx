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

const PLC_SERIES: Array<[string, string]> = [
  ['Q', 'Q'],
  ['L', 'L'],
  ['iQ-F', 'iQ-F'],
  ['iQ-L', 'iQ-L'],
  ['iQ-R', 'iQ-R'],
];
const TRANSPORTS: Array<[string, string]> = [['tcp', 'TCP'], ['udp', 'UDP (unicast)']];
const FRAMES: Array<[string, string]> = [['3E', '3E'], ['4E', '4E']];
const ENCODINGS: Array<[string, string]> = [['binary', 'Binary'], ['ascii', 'ASCII']];

export const MitsubishiMcConnectionFields: React.FC<ProtocolFieldsProps> = ({ values, errors, setField }) => {
  const uid = useId();
  const id = (name: string) => `${uid}-mc-${name}`;
  return (
    <div className="p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] space-y-3">
      <PrerequisiteBox items={PROTOCOL_PREREQUISITES.mitsubishi_mc || []} />
      <SectionTitle>Basic</SectionTitle>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2">
          <FieldLabel htmlFor={id('host')}>PLC IP / Host*</FieldLabel>
          <TypeableInput id={id('host')} value={values.host || ''} onChange={(value) => setField('host', value)} placeholder="192.168.10.30" />
          <FieldError errors={errors} name="host" />
        </div>
        <div>
          <FieldLabel htmlFor={id('port')}>{values.transport === 'udp' ? 'UDP' : 'TCP'} port*</FieldLabel>
          <TypeableInput id={id('port')} type="number" min={1} max={65535} value={values.port || ''} onChange={(value) => setField('port', value)} />
          <FieldHint>Must match GX Works / Ethernet open settings.</FieldHint>
          <FieldError errors={errors} name="port" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('series')}>PLC series / profile*</FieldLabel>
          <TypeableSelect id={id('series')} value={values.plc_series || 'Q'} onChange={(value) => setField('plc_series', value)} options={PLC_SERIES} />
          <FieldError errors={errors} name="plc_series" />
        </div>
        <div>
          <FieldLabel htmlFor={id('timeout')}>Timeout (ms)*</FieldLabel>
          <TypeableInput id={id('timeout')} type="number" min={200} max={30000} value={values.timeout_ms || ''} onChange={(value) => setField('timeout_ms', value)} />
          <FieldError errors={errors} name="timeout_ms" />
        </div>
      </div>
      <AdvancedDetails hint="Frame/transport profile and MC routing fields; leave routing numbers at their defaults unless required by the PLC network.">
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('transport')}>Transport</FieldLabel>
            <TypeableSelect id={id('transport')} value={values.transport || 'tcp'} onChange={(value) => setField('transport', value)} options={TRANSPORTS} />
            {values.transport === 'udp' && <FieldHint>Requires an explicit UDP endpoint in the Collector allowlist.</FieldHint>}
            <FieldError errors={errors} name="transport" />
          </div>
          <div>
            <FieldLabel htmlFor={id('frame')}>Frame</FieldLabel>
            <TypeableSelect id={id('frame')} value={values.frame || '3E'} onChange={(value) => setField('frame', value)} options={FRAMES} />
            <FieldError errors={errors} name="frame" />
          </div>
          <div>
            <FieldLabel htmlFor={id('encoding')}>Encoding</FieldLabel>
            <TypeableSelect id={id('encoding')} value={values.encoding || 'binary'} onChange={(value) => setField('encoding', value)} options={ENCODINGS} />
            <FieldError errors={errors} name="encoding" />
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('network_no')}>Network number</FieldLabel>
            <TypeableInput id={id('network_no')} type="number" min={0} max={239} value={values.network_no || ''} onChange={(value) => setField('network_no', value)} />
            <FieldError errors={errors} name="network_no" />
          </div>
          <div>
            <FieldLabel htmlFor={id('pc_no')}>PC number</FieldLabel>
            <TypeableInput id={id('pc_no')} type="number" min={0} max={255} value={values.pc_no || ''} onChange={(value) => setField('pc_no', value)} />
            <FieldError errors={errors} name="pc_no" />
          </div>
          <div>
            <FieldLabel htmlFor={id('module_io')}>Module I/O number</FieldLabel>
            <TypeableInput id={id('module_io')} type="number" min={0} max={65535} value={values.module_io || ''} onChange={(value) => setField('module_io', value)} />
            <FieldHint>Default 1023 (0x03FF).</FieldHint>
            <FieldError errors={errors} name="module_io" />
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('station_no')}>Station number</FieldLabel>
            <TypeableInput id={id('station_no')} type="number" min={0} max={31} value={values.station_no || ''} onChange={(value) => setField('station_no', value)} />
            <FieldError errors={errors} name="station_no" />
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
