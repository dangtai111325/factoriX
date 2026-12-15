import React, { useId } from 'react';
import { PROTOCOL_PREREQUISITES } from './prerequisites';
import { SQL_DEFAULT_PORTS } from './protocolConfig';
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

const ENGINES: Array<[string, string]> = [
  ['postgresql', 'PostgreSQL'],
  ['mysql', 'MySQL'],
  ['mariadb', 'MariaDB'],
  ['sqlserver', 'Microsoft SQL Server'],
];
const TLS_MODES: Array<[string, string]> = [
  ['verify_full', 'Verify server certificate (verify_full)'],
  ['disable', 'Disable TLS'],
];

export const SqlDatabaseConnectionFields: React.FC<ProtocolFieldsProps> = ({ values, errors, setField, secretSlot }) => {
  const uid = useId();
  const id = (name: string) => `${uid}-sql-${name}`;
  const engine = values.engine || 'postgresql';
  const defaultPort = SQL_DEFAULT_PORTS[engine] || 5432;
  return (
    <div className="p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] space-y-3">
      <PrerequisiteBox items={PROTOCOL_PREREQUISITES.sql_database || []} />
      <SectionTitle>Basic</SectionTitle>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('engine')}>Database engine*</FieldLabel>
          <TypeableSelect id={id('engine')} value={engine} onChange={(value) => setField('engine', value)} options={ENGINES} />
          <FieldError errors={errors} name="engine" />
        </div>
        <div>
          <FieldLabel htmlFor={id('host')}>Host*</FieldLabel>
          <TypeableInput id={id('host')} value={values.host || ''} onChange={(value) => setField('host', value)} placeholder="10.10.1.20" />
          <FieldError errors={errors} name="host" />
        </div>
        <div>
          <FieldLabel htmlFor={id('port')}>TCP port</FieldLabel>
          <TypeableInput id={id('port')} type="number" min={1} max={65535} value={values.port || ''} onChange={(value) => setField('port', value)} placeholder={`Engine default (${defaultPort})`} />
          <FieldError errors={errors} name="port" />
        </div>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('database')}>Database*</FieldLabel>
          <TypeableInput id={id('database')} value={values.database || ''} onChange={(value) => setField('database', value)} placeholder="mes" />
          <FieldError errors={errors} name="database" />
        </div>
        <div>
          <FieldLabel htmlFor={id('schema')}>Schema (optional)</FieldLabel>
          <TypeableInput id={id('schema')} value={values.schema_name || ''} onChange={(value) => setField('schema_name', value)} placeholder="public / dbo" />
          <FieldError errors={errors} name="schema_name" />
        </div>
        <div>
          <FieldLabel htmlFor={id('username')}>Username (read-only)*</FieldLabel>
          <TypeableInput id={id('username')} value={values.username || ''} onChange={(value) => setField('username', value)} placeholder="factorix_ro" />
          <FieldError errors={errors} name="username" />
        </div>
      </div>
      {secretSlot && <div className="grid grid-cols-2 gap-3">{secretSlot}</div>}
      <div className="grid grid-cols-3 gap-3">
        <div>
          <FieldLabel htmlFor={id('tls')}>TLS mode*</FieldLabel>
          <TypeableSelect id={id('tls')} value={values.tls_mode || 'verify_full'} onChange={(value) => setField('tls_mode', value)} options={TLS_MODES} />
          <FieldError errors={errors} name="tls_mode" />
        </div>
        <div>
          <FieldLabel htmlFor={id('connect_timeout')}>Connect timeout (ms)*</FieldLabel>
          <TypeableInput id={id('connect_timeout')} type="number" min={200} max={30000} value={values.connect_timeout_ms || ''} onChange={(value) => setField('connect_timeout_ms', value)} />
          <FieldError errors={errors} name="connect_timeout_ms" />
        </div>
        <div>
          <FieldLabel htmlFor={id('query_timeout')}>Query timeout (ms)*</FieldLabel>
          <TypeableInput id={id('query_timeout')} type="number" min={200} max={30000} value={values.query_timeout_ms || ''} onChange={(value) => setField('query_timeout_ms', value)} />
          <FieldError errors={errors} name="query_timeout_ms" />
        </div>
      </div>
      <AdvancedDetails hint="Connection pool sizing and TLS certificate reference. The trusted CA file is managed by the collector; no arbitrary CA secret input is shown here.">
        <div className="grid grid-cols-3 gap-3">
          <div>
            <FieldLabel htmlFor={id('pool')}>Pool size</FieldLabel>
            <TypeableInput id={id('pool')} type="number" min={1} max={4} value={values.pool_size || ''} onChange={(value) => setField('pool_size', value)} />
            <FieldHint>Small per-Connection pool (1–4).</FieldHint>
            <FieldError errors={errors} name="pool_size" />
          </div>
        </div>
      </AdvancedDetails>
    </div>
  );
};
