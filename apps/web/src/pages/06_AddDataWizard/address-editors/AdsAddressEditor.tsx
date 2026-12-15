import React, { useId } from 'react';
import type { AddressEditorProps } from './types';
import {
  addressCapabilities,
  mergeProtocolAddress,
} from './addressModel';
import {
  BrowsePanel,
  Field,
  NativeTypeSelect,
  clearFields,
  fieldError,
  inputCls,
  monoInputCls,
  setIntField,
  setTextField,
  textValue,
} from './editorUi';

export const AdsAddressEditor: React.FC<AddressEditorProps> = ({
  value,
  onChange,
  config,
  browse,
  onPickMany,
  errors,
}) => {
  const prefix = useId();
  const id = (key: string) => `${prefix}-${key}`;
  const mode = textValue(value.address_mode) || 'symbol';
  const nativeType = textValue(value.native_type);
  const isString = nativeType === 'string';
  const capabilities = addressCapabilities('beckhoff_ads', config);
  const canBrowse = Boolean(browse) && capabilities.canBrowse;

  const changeMode = (nextMode: string) => {
    let next: Record<string, unknown> = { ...value, address_mode: nextMode };
    if (nextMode === 'symbol') {
      next = clearFields(next, 'index_group', 'index_offset');
    } else {
      next = clearFields(next, 'symbol');
    }
    onChange(next);
  };

  const changeNativeType = (nextType: string) => {
    let next = setTextField(value, 'native_type', nextType);
    if (nextType === 'string') {
      if (next.string_length === undefined) next.string_length = 80;
    } else {
      next = clearFields(next, 'string_length');
    }
    onChange(next);
  };

  const pickSingle = (address: Record<string, unknown>) => {
    onChange(mergeProtocolAddress('beckhoff_ads', value, address));
  };

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field
          id={id('mode')}
          label="Address mode"
          required
          error={fieldError(errors, 'address_mode')}
          help="Symbolic access is the normal path; index group/offset is an advanced fallback."
          className="sm:col-span-2"
        >
          <select
            id={id('mode')}
            value={mode}
            onChange={(event) => changeMode(event.target.value)}
            className={inputCls}
          >
            <option value="symbol">Symbol (recommended)</option>
            <option value="index_offset">Index group / offset (advanced)</option>
          </select>
        </Field>

        {mode === 'symbol' && (
          <Field
            id={id('symbol')}
            label="Symbol"
            required
            error={fieldError(errors, 'symbol')}
            help="TwinCAT variable name, e.g. GVL.MotorSpeed or GVL.Speed[0]."
            className="sm:col-span-2"
          >
            <input
              id={id('symbol')}
              type="text"
              value={textValue(value.symbol)}
              onChange={(event) => onChange(setTextField(value, 'symbol', event.target.value))}
              placeholder="GVL.MotorSpeed"
              className={monoInputCls}
            />
          </Field>
        )}

        {mode === 'index_offset' && (
          <>
            <p className="sm:col-span-2 text-[11px] bg-[#FFF6E5] border border-[#FFE3B3] rounded px-2.5 py-1.5 text-[#7A4B00]">
              Advanced fallback: use the index group and offset reported by TwinCAT for this variable.
            </p>
            <Field
              id={id('group')}
              label="Index group"
              required
              error={fieldError(errors, 'index_group', 'address_mode')}
              help="Unsigned 32-bit integer."
            >
              <input
                id={id('group')}
                type="number"
                min={0}
                max={4294967295}
                value={textValue(value.index_group)}
                onChange={(event) => onChange(setIntField(value, 'index_group', event.target.value))}
                placeholder="e.g. 16448"
                className={monoInputCls}
              />
            </Field>
            <Field
              id={id('offset')}
              label="Index offset"
              required
              error={fieldError(errors, 'index_offset')}
              help="Unsigned 32-bit integer."
            >
              <input
                id={id('offset')}
                type="number"
                min={0}
                max={4294967295}
                value={textValue(value.index_offset)}
                onChange={(event) => onChange(setIntField(value, 'index_offset', event.target.value))}
                placeholder="e.g. 51029"
                className={monoInputCls}
              />
            </Field>
          </>
        )}

        <NativeTypeSelect
          id={id('native')}
          protocol="beckhoff_ads"
          value={nativeType}
          onChange={changeNativeType}
          error={fieldError(errors, 'native_type')}
        />

        {isString && (
          <Field
            id={id('strlen')}
            label="String length"
            required
            error={fieldError(errors, 'string_length')}
            help="1–1024 bytes."
          >
            <input
              id={id('strlen')}
              type="number"
              min={1}
              max={1024}
              value={textValue(value.string_length)}
              onChange={(event) => onChange(setIntField(value, 'string_length', event.target.value))}
              placeholder="e.g. 80"
              className={monoInputCls}
            />
          </Field>
        )}

        <Field
          id={id('array-length')}
          label="Array length (optional)"
          error={fieldError(errors, 'array_length')}
          help="1–128; scalar reads leave this empty or use 1."
        >
          <input
            id={id('array-length')}
            type="number"
            min={1}
            max={128}
            value={textValue(value.array_length)}
            onChange={(event) => onChange(setIntField(value, 'array_length', event.target.value))}
            placeholder="1"
            className={monoInputCls}
          />
        </Field>
      </div>

      {canBrowse && browse && (
        <BrowsePanel
          protocol="beckhoff_ads"
          browse={browse}
          onPick={pickSingle}
          onPickMany={onPickMany}
          buttonLabel="Browse TwinCAT symbols"
        />
      )}
    </div>
  );
};
