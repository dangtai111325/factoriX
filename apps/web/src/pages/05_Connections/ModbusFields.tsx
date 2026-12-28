import React from 'react';

interface ModbusInputs {
  modbusHost: string;
  modbusPort: number;
  unitId: number;
  modbusTimeout: number;
  modbusRetries: number;
}

type NumericKey = Exclude<keyof ModbusInputs, 'modbusHost'>;
const limits: Record<NumericKey, { label: string; min: number; max: number; hint: string }> = {
  modbusPort: { label: 'Port', min: 1, max: 65535, hint: 'Usually 502 for Modbus TCP.' },
  unitId: { label: 'Default Unit ID', min: 0, max: 247, hint: 'Use the device ID. Fields may override it.' },
  modbusTimeout: { label: 'Timeout (ms)', min: 200, max: 30000, hint: 'Wait per request, in milliseconds.' },
  modbusRetries: { label: 'Retries', min: 0, max: 5, hint: 'Extra attempts after a failed request.' },
};

function validHost(value: string): boolean {
  if (value.length > 253 || /[\s\/?#@]/.test(value)) return false;
  if (value.includes(':')) {
    // A plain IPv6 address is allowed. A host plus a port belongs in two inputs.
    try { return new URL('http://[' + value + ']/').hostname.length > 2; } catch { return false; }
  }
  if (/^[\d.]+$/.test(value)) return value.split('.').length === 4 && value.split('.').every((part) => /^\d{1,3}$/.test(part) && Number(part) < 256);
  return value.replace(/\.$/, '').split('.').every((part) => /^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$/i.test(part));
}

export function validateModbusInputs(values: ModbusInputs): Record<string, string> {
  const errors: Record<string, string> = {};
  const host = values.modbusHost.trim();
  if (!host) errors.modbusHost = 'Enter a host name or IP address.';
  else if (!validHost(host)) errors.modbusHost = 'Enter only a host name or IP address. Put the port in the Port field.';
  for (const key of Object.keys(limits) as NumericKey[]) {
    const { label, min, max } = limits[key];
    if (!Number.isInteger(values[key]) || values[key] < min || values[key] > max) {
      errors[key] = label + ' must be a whole number from ' + min + ' to ' + max + '.';
    }
  }
  return errors;
}

interface Props {
  prefix: string;
  values: ModbusInputs;
  errors: Record<string, string>;
  labelClass: string;
  inputClass: string;
  onHost: (host: string) => void;
  onNumber: (key: NumericKey, value: number) => void;
}

export function ModbusFields({ prefix, values, errors, labelClass, inputClass, onHost, onNumber }: Props) {
  const field = (key: keyof ModbusInputs) => {
    const id = prefix + '-' + key;
    const error = errors[key];
    const attrs = {
      id, required: true, className: inputClass,
      'aria-invalid': Boolean(error),
      'aria-describedby': id + '-hint' + (error ? ' ' + id + '-error' : ''),
    };
    const config = key === 'modbusHost' ? null : limits[key];
    return (
      <div className={key === 'modbusHost' ? 'sm:col-span-2' : undefined}>
        <label className={labelClass} htmlFor={id}>{config?.label || 'Host'} *</label>
        {key === 'modbusHost' ? (
          <input {...attrs} value={values.modbusHost} onChange={(e) => onHost(e.target.value)} placeholder="plc-01.example.local" autoCapitalize="none" spellCheck={false} />
        ) : (
          <input {...attrs} type="number" min={limits[key].min} max={limits[key].max} step={1}
            value={Number.isFinite(values[key]) ? values[key] : ''} onChange={(e) => onNumber(key, e.target.valueAsNumber)} />
        )}
        <p id={id + '-hint'} className="text-[11px] text-slate-600 mt-0.5">
          {config ? config.hint + ' ' + config.min + '–' + config.max + '.' : 'Use an address reachable from this Edge, for example 192.0.2.10.'}
        </p>
        {error && <p id={id + '-error'} className="text-[11px] text-red-700 mt-0.5">{error}</p>}
      </div>
    );
  };
  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 p-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC]">
      {field('modbusHost')}
      {field('modbusPort')}
      {field('unitId')}
      {field('modbusTimeout')}
      {field('modbusRetries')}
    </div>
  );
}
