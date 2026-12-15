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
  type ProtocolFieldsProps,
} from './ProtocolFieldsUi';

export const BeckhoffAdsConnectionFields: React.FC<ProtocolFieldsProps> = ({ values, errors, setField }) => {
  const uid = useId();
  const id = (name: string) => `${uid}-ads-${name}`;
  const host = (values.host || '').trim();
  const isIpv4 = /^(?:\d{1,3}\.){3}\d{1,3}$/.test(host) && host.split('.').every((part) => Number(part) <= 255);
  // Suggested only; never persisted automatically. The operator must verify it in TwinCAT.
  const targetPlaceholder = isIpv4 ? `${host}.1.1` : '192.168.10.60.1.1';
  return (
    <div className="p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] space-y-3">
      <PrerequisiteBox items={PROTOCOL_PREREQUISITES.beckhoff_ads || []} />
      <SectionTitle>Basic</SectionTitle>
      <div className="grid grid-cols-3 gap-3">
        <div className="col-span-2">
          <FieldLabel htmlFor={id('host')}>PLC IP / Host*</FieldLabel>
          <TypeableInput id={id('host')} value={values.host || ''} onChange={(value) => setField('host', value)} placeholder="192.168.10.60" />
          <FieldError errors={errors} name="host" />
        </div>
        <div>
          <FieldLabel htmlFor={id('port')}>TCP port*</FieldLabel>
          <TypeableInput id={id('port')} type="number" min={1} max={65535} value={values.port || ''} onChange={(value) => setField('port', value)} />
          <FieldError errors={errors} name="port" />
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div>
          <FieldLabel htmlFor={id('source_ams')}>Source AMS Net ID*</FieldLabel>
          <TypeableInput id={id('source_ams')} value={values.source_ams_net_id || ''} onChange={(value) => setField('source_ams_net_id', value)} placeholder="192.168.10.10.1.1" />
          <FieldHint>FactoriX Edge identity. Six octets, not an IP address.</FieldHint>
          <FieldError errors={errors} name="source_ams_net_id" />
        </div>
        <div>
          <FieldLabel htmlFor={id('target_ams')}>Target AMS Net ID*</FieldLabel>
          <TypeableInput id={id('target_ams')} value={values.target_ams_net_id || ''} onChange={(value) => setField('target_ams_net_id', value)} placeholder={targetPlaceholder} />
          <FieldHint>Verify in TwinCAT; a suggested value is never saved without your entry.</FieldHint>
          <FieldError errors={errors} name="target_ams_net_id" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('target_port')}>Target ADS port*</FieldLabel>
          <TypeableInput id={id('target_port')} type="number" min={1} max={65535} value={values.target_ads_port || ''} onChange={(value) => setField('target_ads_port', value)} />
          <FieldHint>851 is common for TwinCAT 3 PLC runtime 1.</FieldHint>
          <FieldError errors={errors} name="target_ads_port" />
        </div>
        <div>
          <FieldLabel htmlFor={id('timeout')}>Timeout (ms)*</FieldLabel>
          <TypeableInput id={id('timeout')} type="number" min={200} max={30000} value={values.timeout_ms || ''} onChange={(value) => setField('timeout_ms', value)} />
          <FieldError errors={errors} name="timeout_ms" />
        </div>
      </div>
      <AdvancedDetails hint="Local ADS endpoint and retry policy. Route credentials stay in the collector's secret store and are not configured here.">
        <div className="grid grid-cols-2 gap-3">
          <div>
            <FieldLabel htmlFor={id('source_port')}>Source ADS port (optional)</FieldLabel>
            <TypeableInput id={id('source_port')} type="number" min={1} max={65535} value={values.source_ads_port || ''} onChange={(value) => setField('source_ads_port', value)} placeholder="Auto / library default" />
            <FieldError errors={errors} name="source_ads_port" />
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
