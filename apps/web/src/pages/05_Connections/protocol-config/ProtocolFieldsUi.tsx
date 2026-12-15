import React from 'react';

export const PROTOCOL_INPUT_CLS =
  'w-full px-3 py-1.5 rounded-lg border border-[#CBD5E1] bg-white text-xs font-mono text-[#0B2545] outline-none focus:border-[#134074] disabled:opacity-60';
export const PROTOCOL_LABEL_CLS = 'block text-xs font-bold text-[#475569] mb-1';

export interface ProtocolFieldsProps {
  values: Record<string, string>;
  errors: Record<string, string>;
  setField: (key: string, value: string) => void;
  /** SQL: the password input rendered by ConnectionFormModal through the encrypted secret flow. */
  secretSlot?: React.ReactNode;
}

export const FieldError: React.FC<{ errors: Record<string, string>; name: string }> = ({ errors, name }) =>
  errors[name] ? <p className="text-[11px] text-red-600 mt-0.5">{errors[name]}</p> : null;

export const FieldLabel: React.FC<{ htmlFor: string; children: React.ReactNode }> = ({ htmlFor, children }) => (
  <label className={PROTOCOL_LABEL_CLS} htmlFor={htmlFor}>
    {children}
  </label>
);

export const FieldHint: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <p className="text-[10px] text-[#64748B] mt-0.5">{children}</p>
);

export const PrerequisiteBox: React.FC<{ items: string[] }> = ({ items }) => (
  <div className="p-2.5 rounded-lg bg-white border border-[#E2E8F0] text-[11px] text-[#475569] leading-relaxed space-y-1">
    <div className="text-[10px] font-bold uppercase tracking-wider text-[#64748B]">Before you connect</div>
    <ul className="list-disc pl-4 space-y-0.5">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  </div>
);

export const SectionTitle: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div className="text-[10px] font-bold uppercase tracking-wider text-[#64748B]">{children}</div>
);

export const AdvancedDetails: React.FC<{ children: React.ReactNode; hint?: string }> = ({ children, hint }) => (
  <details className="pt-2 border-t border-[#E2E8F0]">
    <summary className="cursor-pointer text-xs font-bold text-[#475569] select-none">Advanced</summary>
    <div className="pt-3 space-y-3">
      {hint && <p className="text-[10px] text-[#64748B]">{hint}</p>}
      {children}
    </div>
  </details>
);

export const TypeableInput: React.FC<{
  id: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  type?: 'text' | 'number';
  min?: number;
  max?: number;
  step?: number;
  ariaLabel?: string;
}> = ({ id, value, onChange, placeholder, type = 'text', min, max, step, ariaLabel }) => (
  <input
    id={id}
    aria-label={ariaLabel}
    type={type}
    min={min}
    max={max}
    step={step}
    value={value}
    onChange={(event) => onChange(event.target.value)}
    placeholder={placeholder}
    className={PROTOCOL_INPUT_CLS}
  />
);

export const TypeableSelect: React.FC<{
  id: string;
  value: string;
  onChange: (value: string) => void;
  options: ReadonlyArray<readonly [string, string]>;
  ariaLabel?: string;
}> = ({ id, value, onChange, options, ariaLabel }) => (
  <select
    id={id}
    aria-label={ariaLabel}
    value={value}
    onChange={(event) => onChange(event.target.value)}
    className={PROTOCOL_INPUT_CLS}
  >
    {options.map(([optionValue, label]) => (
      <option key={optionValue} value={optionValue}>
        {label}
      </option>
    ))}
  </select>
);
