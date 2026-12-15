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

const MAX_APDU: Array<[string, string]> = [
  ['480', '480 (default)'],
  ['50', '50'],
  ['128', '128'],
  ['206', '206'],
  ['1024', '1024'],
  ['1476', '1476'],
];

export const BacnetIpConnectionFields: React.FC<ProtocolFieldsProps> = ({ values, errors, setField }) => {
  const uid = useId();
  const id = (name: string) => `${uid}-bacnet-${name}`;
  return (
    <div className="p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] space-y-3">
      <PrerequisiteBox items={PROTOCOL_PREREQUISITES.bacnet_ip || []} />
      <SectionTitle>Basic</SectionTitle>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2">
          <FieldLabel htmlFor={id('host')}>Target device / router IP*</FieldLabel>
          <TypeableInput id={id('host')} value={values.host || ''} onChange={(value) => setField('host', value)} placeholder="192.168.10.70" />
          <FieldError errors={errors} name="host" />
        </div>
        <div>
          <FieldLabel htmlFor={id('port')}>UDP port*</FieldLabel>
          <TypeableInput id={id('port')} type="number" min={1} max={65535} value={values.port || ''} onChange={(value) => setField('port', value)} />
          <FieldHint>Standard BACnet/IP UDP port is 47808.</FieldHint>
          <FieldError errors={errors} name="port" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('local_device')}>Local Device Instance*</FieldLabel>
          <TypeableInput id={id('local_device')} type="number" min={0} max={4194302} value={values.local_device_instance || ''} onChange={(value) => setField('local_device_instance', value)} placeholder="Site-assigned unique ID" />
          <FieldError errors={errors} name="local_device_instance" />
        </div>
        <div>
          <FieldLabel htmlFor={id('target_device')}>Target Device Instance</FieldLabel>
          <TypeableInput id={id('target_device')} type="number" min={0} max={4194302} value={values.target_device_instance || ''} onChange={(value) => setField('target_device_instance', value)} placeholder="e.g. 1234 (recommended)" />
          <FieldError errors={errors} name="target_device_instance" />
        </div>
        <div>
          <FieldLabel htmlFor={id('timeout')}>Timeout (ms)*</FieldLabel>
          <TypeableInput id={id('timeout')} type="number" min={200} max={30000} value={values.timeout_ms || ''} onChange={(value) => setField('timeout_ms', value)} />
          <FieldError errors={errors} name="timeout_ms" />
        </div>
      </div>
      <AdvancedDetails hint="Local bind interface, BACnet router addressing and APDU sizing. Leave DNET 0 and DADR empty for a directly reachable device.">
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('bind')}>Local bind interface/IP</FieldLabel>
            <TypeableInput id={id('bind')} value={values.local_bind_ip || ''} onChange={(value) => setField('local_bind_ip', value)} placeholder="Auto / selected OT interface" />
            <FieldError errors={errors} name="local_bind_ip" />
          </div>
          <div>
            <FieldLabel htmlFor={id('dnet')}>Target DNET</FieldLabel>
            <TypeableInput id={id('dnet')} type="number" min={0} max={65534} value={values.dnet || ''} onChange={(value) => setField('dnet', value)} />
            <FieldHint>0 for direct local device.</FieldHint>
            <FieldError errors={errors} name="dnet" />
          </div>
          <div>
            <FieldLabel htmlFor={id('dadr')}>Target DADR (hex)</FieldLabel>
            <TypeableInput id={id('dadr')} value={values.dadr || ''} onChange={(value) => setField('dadr', value)} placeholder="Empty for direct device" />
            <FieldHint>1–6 hex octets, e.g. 01020304 (use with DNET).</FieldHint>
            <FieldError errors={errors} name="dadr" />
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('apdu')}>Max APDU</FieldLabel>
            <TypeableSelect id={id('apdu')} value={values.max_apdu || '480'} onChange={(value) => setField('max_apdu', value)} options={MAX_APDU} />
            <FieldError errors={errors} name="max_apdu" />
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
