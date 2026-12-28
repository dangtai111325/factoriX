import { countLabel } from '../../../lib/countLabel';
import React, { useId, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Loader2, Search } from 'lucide-react';
import { Button } from '../../../components/common/Button';
import type {
  AddressBrowseFn,
  AddressBrowseItem,
  AddressEditorProps,
  AddressFieldError,
  AddressProtocol,
} from './types';
import {
  GENERIC_CIP_QUICK_PARSE_EXAMPLES,
  NATIVE_TYPES_BY_PROTOCOL,
  QUICK_PARSE_EXAMPLES,
  browseItemDetail,
  browseItemLabel,
  browseItemToAddress,
  isGenericCipProfile,
  mergeProtocolAddress,
  parseQuickAddress,
} from './addressModel';

export const inputCls =
  'w-full px-3 py-1.5 rounded-lg border border-[#CBD5E1] bg-white text-xs text-[#0B2545] outline-none focus:border-[#134074] focus:ring-2 focus:ring-[#134074]/10 disabled:bg-slate-100 disabled:text-slate-500';
export const monoInputCls = `${inputCls} font-mono`;
export const labelCls = 'block text-[11px] font-bold uppercase tracking-wide text-[#657794] mb-1';
export const helpCls = 'text-[10px] text-slate-500 mt-1';
export const errorCls = 'text-[11px] text-red-600 mt-1';

export function fieldError(errors: AddressFieldError[] | undefined, ...keys: string[]): string | undefined {
  if (!errors || errors.length === 0) return undefined;
  const match = errors.find((item) => keys.includes(item.path));
  return match?.message;
}

export function textValue(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '';
}

export function setTextField(current: Record<string, unknown>, key: string, raw: string): Record<string, unknown> {
  const next = { ...current };
  if (raw === '') delete next[key];
  else next[key] = raw;
  return next;
}

export function setIntField(current: Record<string, unknown>, key: string, raw: string): Record<string, unknown> {
  const next = { ...current };
  if (raw === '') {
    delete next[key];
    return next;
  }
  if (/^-?\d+$/.test(raw)) {
    const parsed = Number(raw);
    next[key] = Number.isSafeInteger(parsed) ? parsed : raw;
  } else {
    next[key] = raw;
  }
  return next;
}

export function clearFields(current: Record<string, unknown>, ...keys: string[]): Record<string, unknown> {
  const next = { ...current };
  keys.forEach((key) => delete next[key]);
  return next;
}

interface FieldProps {
  id: string;
  label: string;
  required?: boolean;
  error?: string;
  help?: string;
  className?: string;
  children: React.ReactNode;
}

export const Field: React.FC<FieldProps> = ({ id, label, required, error, help, className = '', children }) => (
  <div className={className}>
    <label htmlFor={id} className={labelCls}>
      {label}
      {required && <span className="text-[#EF1B24]"> *</span>}
    </label>
    {children}
    {error ? (
      <p id={`${id}-err`} className={errorCls} role="alert">
        {error}
      </p>
    ) : (
      help && <p className={helpCls}>{help}</p>
    )}
  </div>
);

interface NativeTypeSelectProps {
  id: string;
  protocol: AddressProtocol;
  value: unknown;
  onChange: (value: string) => void;
  label?: string;
  labels?: Record<string, string>;
  options?: readonly string[];
  optional?: boolean;
  optionalLabel?: string;
  error?: string;
  help?: string;
  required?: boolean;
  className?: string;
}

export const NativeTypeSelect: React.FC<NativeTypeSelectProps> = ({
  id,
  protocol,
  value,
  onChange,
  label = 'Native datatype',
  labels,
  options,
  optional = false,
  optionalLabel = 'Auto (from property)',
  error,
  help,
  required = true,
  className,
}) => {
  const available = options || NATIVE_TYPES_BY_PROTOCOL[protocol];
  const current = textValue(value);
  return (
    <Field id={id} label={label} required={!optional && required} error={error} help={help} className={className}>
      <select
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-err` : undefined}
        value={current}
        onChange={(event) => onChange(event.target.value)}
        className={inputCls}
      >
        {optional && <option value="">{optionalLabel}</option>}
        {!optional && current === '' && <option value="">Select datatype…</option>}
        {current !== '' && !available.includes(current) && (
          <option value={current}>{current} (unsupported)</option>
        )}
        {available.map((option) => (
          <option key={option} value={option}>
            {labels?.[option] || option}
          </option>
        ))}
      </select>
    </Field>
  );
};

interface QuickParseBarProps {
  protocol: AddressProtocol;
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  config?: Record<string, unknown>;
}

export const QuickParseBar: React.FC<QuickParseBarProps> = ({ protocol, value, onChange, config }) => {
  const inputId = useId();
  const genericCip = protocol === 'ethernet_ip' && isGenericCipProfile(config);
  const examples = protocol === 'ethernet_ip'
    ? genericCip
      ? GENERIC_CIP_QUICK_PARSE_EXAMPLES
      : QUICK_PARSE_EXAMPLES.ethernet_ip.filter((example) => !/^cip:/i.test(example))
    : QUICK_PARSE_EXAMPLES[protocol];
  const [text, setText] = useState('');
  const [error, setError] = useState<string | undefined>(undefined);

  const run = (raw: string) => {
    const result = parseQuickAddress(protocol, raw);
    if (!result.ok || !result.address) {
      setError(result.error || 'Could not parse that address.');
      return;
    }
    if (protocol === 'ethernet_ip') {
      const parsedMode = result.address.address_mode === 'cip_object' ? 'cip_object' : 'tag';
      const expectedMode = genericCip ? 'cip_object' : 'tag';
      if (parsedMode !== expectedMode) {
        setError(
          genericCip
            ? 'This connection uses Generic CIP; enter cip:class/instance/attribute.'
            : 'This connection uses Logix tags; enter a tag path.',
        );
        return;
      }
    }
    setError(undefined);
    onChange(mergeProtocolAddress(protocol, value, result.address));
  };

  return (
    <div className="rounded-lg border border-[#E3EAF3] bg-[#F9FAFD] px-3 py-2.5 space-y-1.5">
      <label htmlFor={inputId} className={labelCls}>
        Quick-Parse
      </label>
      <div className="flex items-center gap-2">
        <input
          id={inputId}
          type="text"
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            if (error) setError(undefined);
          }}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              event.stopPropagation();
              run(text);
            }
          }}
          placeholder={`e.g. ${examples[0]}`}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${inputId}-err` : undefined}
          className={`${monoInputCls} flex-1 min-w-0`}
        />
        <Button type="button" variant="outline" size="sm" onClick={() => run(text)} disabled={!text.trim()}>
          Parse
        </Button>
      </div>
      {error && (
        <p id={`${inputId}-err`} role="alert" className={errorCls}>
          {error}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[10px] text-[#657794]">Examples:</span>
        {examples.map((example) => (
          <button
            key={example}
            type="button"
            onClick={() => {
              setText(example);
              run(example);
            }}
            className="px-2 py-0.5 rounded-full border border-[#D4DFEC] bg-white text-[10px] font-mono text-[#334568] hover:border-[#2A82E7] hover:text-[#111B37]"
          >
            {example}
          </button>
        ))}
      </div>
    </div>
  );
};

interface BrowsePanelProps {
  protocol: AddressProtocol;
  browse: AddressBrowseFn;
  onPick: (address: Record<string, unknown>) => void;
  onPickMany?: (addresses: Record<string, unknown>[]) => void;
  buttonLabel: string;
}

export const BrowsePanel: React.FC<BrowsePanelProps> = ({ protocol, browse, onPick, onPickMany, buttonLabel }) => {
  const inputId = useId();
  const [expanded, setExpanded] = useState(false);
  const [prefix, setPrefix] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [items, setItems] = useState<AddressBrowseItem[] | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const requestRef = useRef(0);

  const runSearch = async (nextPrefix: string) => {
    const requestId = ++requestRef.current;
    setLoading(true);
    setError(null);
    try {
      const result = await browse(nextPrefix.trim());
      if (requestId !== requestRef.current) return;
      const list = Array.isArray(result) ? result : result.items;
      setItems(Array.isArray(list) ? list : []);
      setTruncated(Boolean(!Array.isArray(result) && result.truncated));
      setSelected(new Set());
    } catch (err) {
      if (requestId !== requestRef.current) return;
      setItems([]);
      setTruncated(false);
      setError(err instanceof Error ? err.message : 'Browse failed.');
    } finally {
      if (requestId === requestRef.current) setLoading(false);
    }
  };

  const toggle = () => {
    const next = !expanded;
    setExpanded(next);
    if (next && items === null && !loading) void runSearch(prefix);
  };

  const mapped = useMemo(
    () =>
      (items || []).map((item, index) => ({
        index,
        item,
        address: browseItemToAddress(protocol, item),
        label: browseItemLabel(protocol, item) || `Item ${index + 1}`,
        detail: browseItemDetail(protocol, item),
      })),
    [items, protocol],
  );

  const toggleSelected = (index: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  };

  const pickSingle = (address: Record<string, unknown>) => {
    onPick(address);
    setExpanded(false);
  };

  const addSelected = () => {
    const addresses = mapped
      .filter((row) => selected.has(row.index) && row.address)
      .map((row) => row.address as Record<string, unknown>);
    if (addresses.length === 0) {
      setError('Selected items cannot be mapped to field addresses.');
      return;
    }
    setError(null);
    if (onPickMany) onPickMany(addresses);
    else if (addresses[0]) onPick(addresses[0]);
  };

  const selectedCount = Array.from(selected).filter((index) => mapped[index]?.address).length;

  return (
    <div className="space-y-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={toggle}
        aria-expanded={expanded}
        icon={expanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
      >
        {buttonLabel}
      </Button>
      {expanded && (
        <div className="rounded-lg border border-[#E3EAF3] bg-[#F9FAFD] p-3 space-y-2">
          <div className="flex items-center gap-2">
            <label htmlFor={inputId} className="sr-only">
              Browse prefix
            </label>
            <input
              id={inputId}
              type="text"
              value={prefix}
              onChange={(event) => setPrefix(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault();
                  event.stopPropagation();
                  void runSearch(prefix);
                }
              }}
              placeholder="Filter by prefix (optional)"
              className={`${monoInputCls} flex-1 min-w-0`}
            />
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => void runSearch(prefix)}
              disabled={loading}
              icon={loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Search className="w-3.5 h-3.5" />}
            >
              {loading ? 'Browsing…' : 'Search'}
            </Button>
          </div>
          {error && (
            <p role="alert" className="text-[11px] text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1">
              {error}
            </p>
          )}
          {loading && (
            <p className="text-[11px] text-[#657794] flex items-center gap-1.5" role="status">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              Reading items from the source…
            </p>
          )}
          {!loading && items !== null && mapped.length === 0 && !error && (
            <p className="text-[11px] text-[#657794]">No matching items. Try a broader prefix.</p>
          )}
          {!loading && mapped.length > 0 && (
            <div className="max-h-56 overflow-y-auto rounded border border-[#E3EAF3] bg-white divide-y divide-[#EEF2F8]">
              {mapped.map((row) => (
                <div key={`${row.label}-${row.index}`} className="flex items-center gap-2 px-2 py-1.5 text-[11px]">
                  {onPickMany && (
                    <input
                      type="checkbox"
                      aria-label={`Select ${row.label} for multiple add`}
                      checked={selected.has(row.index)}
                      disabled={!row.address}
                      onChange={() => toggleSelected(row.index)}
                      className="shrink-0"
                    />
                  )}
                  <button
                    type="button"
                    disabled={!row.address}
                    onClick={() => row.address && pickSingle(row.address)}
                    className="min-w-0 flex-1 text-left disabled:cursor-not-allowed disabled:text-slate-400 hover:text-[#1D63BD]"
                    title={row.address ? 'Use this address' : 'This item cannot be mapped to a supported address'}
                  >
                    <span className="block font-mono text-[#111B37] break-all hover:text-[#1D63BD]">
                      {row.label}
                    </span>
                    {row.detail && <span className="block text-[10px] text-[#657794]">{row.detail}</span>}
                  </button>
                </div>
              ))}
            </div>
          )}
          {truncated && (
            <p className="text-[10px] text-[#657794]">Showing only {countLabel(mapped.length, 'result')}. Refine the prefix to narrow the list.</p>
          )}
          {onPickMany && (
            <div className="flex items-center justify-between gap-2 pt-0.5">
              <span className="text-[10px] text-[#657794]">
                {selectedCount > 0 ? `${selectedCount} selected` : 'Select several items or click one to use it.'}
              </span>
              <Button
                type="button"
                variant="primary"
                size="sm"
                disabled={selectedCount === 0}
                onClick={addSelected}
              >
                Add selected{selectedCount > 0 ? ` (${selectedCount})` : ''}
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export type { AddressEditorProps };
