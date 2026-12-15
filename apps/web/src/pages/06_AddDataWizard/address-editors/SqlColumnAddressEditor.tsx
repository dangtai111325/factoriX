import React, { useId, useMemo, useState } from 'react';
import { CheckCircle2 } from 'lucide-react';
import { Button } from '../../../components/common/Button';
import type { AddressEditorProps, SqlColumnSpec } from './types';
import {
  addressCapabilities,
  mergeProtocolAddress,
  sqlNativeType,
} from './addressModel';
import {
  BrowsePanel,
  Field,
  NativeTypeSelect,
  fieldError,
  monoInputCls,
  setTextField,
  textValue,
} from './editorUi';

function columnAddress(column: SqlColumnSpec): Record<string, unknown> {
  return { column: column.name, native_type: sqlNativeType(column.type) };
}

export const SqlColumnAddressEditor: React.FC<AddressEditorProps> = ({
  value,
  onChange,
  config,
  browse,
  onPickMany,
  sqlColumns,
  errors,
}) => {
  const prefix = useId();
  const id = (key: string) => `${prefix}-${key}`;
  const column = textValue(value.column);
  const nativeType = textValue(value.native_type);
  const capabilities = addressCapabilities('sql_database', config);
  const canBrowse = Boolean(browse) && capabilities.canBrowse;
  const showColumns = sqlColumns !== undefined && capabilities.canQueryPreview;
  const columns = sqlColumns || [];
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const matched = useMemo(
    () => columns.find((item) => item.name === column),
    [columns, column],
  );
  const suggested = matched ? sqlNativeType(matched.type) : undefined;

  const chooseColumn = (item: SqlColumnSpec) => {
    onChange(mergeProtocolAddress('sql_database', value, columnAddress(item)));
  };

  const toggleSelected = (name: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  const selectedCount = columns.filter((item) => selected.has(item.name)).length;

  const addSelected = () => {
    const addresses = columns.filter((item) => selected.has(item.name)).map(columnAddress);
    if (addresses.length > 0 && onPickMany) onPickMany(addresses);
  };

  const pickSingle = (address: Record<string, unknown>) => {
    onChange(mergeProtocolAddress('sql_database', value, address));
  };

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field
          id={id('column')}
          label="Result column"
          required
          error={fieldError(errors, 'column')}
          help="Column alias exactly as returned by the Snapshot SELECT; letters, digits and underscore."
        >
          <input
            id={id('column')}
            type="text"
            value={column}
            onChange={(event) => onChange(setTextField(value, 'column', event.target.value))}
            placeholder="e.g. temperature"
            className={monoInputCls}
          />
        </Field>

        <NativeTypeSelect
          id={id('native')}
          protocol="sql_database"
          value={nativeType}
          onChange={(nextType) => onChange(setTextField(value, 'native_type', nextType))}
          error={fieldError(errors, 'native_type')}
          help={
            matched && suggested && nativeType && nativeType !== suggested
              ? `Overridden; ${matched.type || 'column metadata'} maps to ${suggested}.`
              : 'Inferred from Query Preview metadata when a column is selected; override if needed.'
          }
        />
      </div>

      {showColumns && (
        <div className="rounded-lg border border-[#E3EAF3] bg-[#F9FAFD] p-3 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-[12px] font-bold text-[#111B37]">Query result columns</h4>
            <span className="text-[10px] text-[#657794]">From the last Query Preview</span>
          </div>
          {columns.length === 0 ? (
            <p className="text-[11px] text-[#657794]">
              No preview columns yet. Run Query Preview in Job Settings, or enter the alias above manually.
            </p>
          ) : (
            <>
              <div className="max-h-48 overflow-y-auto rounded border border-[#E3EAF3] bg-white divide-y divide-[#EEF2F8]">
                {columns.map((item) => {
                  const inferred = sqlNativeType(item.type);
                  const active = item.name === column;
                  return (
                    <div key={item.name} className={`flex items-center gap-2 px-2 py-1.5 text-[11px] ${active ? 'bg-[#EEF5FF]' : ''}`}>
                      {onPickMany && (
                        <input
                          type="checkbox"
                          aria-label={`Select column ${item.name} for multiple add`}
                          checked={selected.has(item.name)}
                          onChange={() => toggleSelected(item.name)}
                          className="shrink-0"
                        />
                      )}
                      <button
                        type="button"
                        onClick={() => chooseColumn(item)}
                        className="min-w-0 flex-1 text-left group"
                        title="Use this column"
                      >
                        <span className={`block font-mono break-all ${active ? 'font-semibold text-[#111B37]' : 'text-[#334568] hover:text-[#1D63BD]'}`}>
                          {item.name}
                        </span>
                        <span className="block text-[10px] text-[#657794]">
                          {item.type || 'unknown type'} → {inferred}
                        </span>
                      </button>
                      {active && <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 shrink-0" aria-label="Selected column" />}
                    </div>
                  );
                })}
              </div>
              {onPickMany && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[10px] text-[#657794]">
                    {selectedCount > 0 ? `${selectedCount} selected` : 'Select several columns or click one to use it.'}
                  </span>
                  <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    disabled={selectedCount === 0}
                    onClick={addSelected}
                  >
                    Add selected column{selectedCount === 1 ? '' : 's'}{selectedCount > 0 ? ` (${selectedCount})` : ''}
                  </Button>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {canBrowse && browse && (
        <BrowsePanel
          protocol="sql_database"
          browse={browse}
          onPick={pickSingle}
          onPickMany={onPickMany}
          buttonLabel="Browse database columns"
        />
      )}
    </div>
  );
};
