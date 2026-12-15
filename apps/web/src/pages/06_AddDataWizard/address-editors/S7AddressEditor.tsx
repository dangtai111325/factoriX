import React, { useId } from 'react';
import type { AddressEditorProps } from './types';
import {
  S7_AREA_LABELS,
  S7_AREAS,
  S7_NATIVE_LABELS,
} from './addressModel';
import {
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

const S7_BYTE_SIZE: Record<string, number> = {
  bool: 1,
  int8: 1,
  uint8: 1,
  int16: 2,
  uint16: 2,
  int32: 4,
  uint32: 4,
  float32: 4,
  int64: 8,
  uint64: 8,
  float64: 8,
};

export const S7AddressEditor: React.FC<AddressEditorProps> = ({ value, onChange, errors }) => {
  const prefix = useId();
  const id = (key: string) => `${prefix}-${key}`;
  const area = textValue(value.area) || 'DB';
  const nativeType = textValue(value.native_type);
  const isDb = area === 'DB';
  const isTimerCounter = area === 'T' || area === 'C';
  const isBool = nativeType === 'bool';
  const isString = nativeType === 'string';
  const stringLength = typeof value.string_length === 'number'
    ? value.string_length
    : Number.parseInt(textValue(value.string_length), 10);

  const readBytes = isString
    ? Number.isInteger(stringLength) && stringLength > 0 ? stringLength + 2 : null
    : S7_BYTE_SIZE[nativeType] ?? null;

  const changeArea = (nextArea: string) => {
    let next: Record<string, unknown> = { ...value, area: nextArea };
    if (nextArea !== 'DB') next = clearFields(next, 'db_number');
    if (nextArea === 'T' || nextArea === 'C') {
      next = { ...next, native_type: 'uint16' };
      next = clearFields(next, 'bit_offset', 'string_length');
    }
    onChange(next);
  };

  const changeNativeType = (nextType: string) => {
    let next: Record<string, unknown> = { ...value, native_type: nextType };
    if (nextType === 'bool') {
      next = clearFields(next, 'string_length');
      if (next.bit_offset === undefined) next.bit_offset = 0;
    } else if (nextType === 'string') {
      next = clearFields(next, 'bit_offset');
      if (next.string_length === undefined) next.string_length = 20;
    } else {
      next = clearFields(next, 'bit_offset', 'string_length');
    }
    onChange(next);
  };

  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
      <Field id={id('area')} label="Memory area" required error={fieldError(errors, 'area')}>
        <select
          id={id('area')}
          value={area}
          onChange={(event) => changeArea(event.target.value)}
          className={inputCls}
        >
          {S7_AREAS.map((item) => (
            <option key={item} value={item}>
              {S7_AREA_LABELS[item]}
            </option>
          ))}
        </select>
      </Field>

      {isDb && (
        <Field
          id={id('db')}
          label="DB number"
          required
          error={fieldError(errors, 'db_number')}
          help="Data Block number (1–65535)."
        >
          <input
            id={id('db')}
            type="number"
            min={1}
            max={65535}
            value={textValue(value.db_number)}
            onChange={(event) => onChange(setIntField(value, 'db_number', event.target.value))}
            placeholder="e.g. 1"
            className={monoInputCls}
          />
        </Field>
      )}

      <Field
        id={id('byte')}
        label={isTimerCounter ? 'Timer / counter element' : 'Byte offset'}
        required
        error={fieldError(errors, 'byte_offset')}
        help={
          isTimerCounter
            ? '0-based timer/counter element index (read as uint16).'
            : '0-based byte address — not a 16-bit register index.'
        }
      >
        <input
          id={id('byte')}
          type="number"
          min={0}
          max={2097151}
          value={textValue(value.byte_offset)}
          onChange={(event) => onChange(setIntField(value, 'byte_offset', event.target.value))}
          placeholder="e.g. 10"
          className={monoInputCls}
        />
      </Field>

      <NativeTypeSelect
        id={id('native')}
        protocol="siemens_s7"
        value={nativeType}
        onChange={changeNativeType}
        options={isTimerCounter ? ['uint16'] : undefined}
        labels={S7_NATIVE_LABELS}
        error={fieldError(errors, 'native_type')}
        help={readBytes !== null ? `Reads ${readBytes} byte${readBytes === 1 ? '' : 's'}.` : undefined}
      />

      {isBool && (
        <Field
          id={id('bit')}
          label="Bit offset"
          required
          error={fieldError(errors, 'bit_offset')}
          help="0–7 within the addressed byte."
        >
          <input
            id={id('bit')}
            type="number"
            min={0}
            max={7}
            value={textValue(value.bit_offset)}
            onChange={(event) => onChange(setIntField(value, 'bit_offset', event.target.value))}
            placeholder="0–7"
            className={monoInputCls}
          />
        </Field>
      )}

      {isString && (
        <Field
          id={id('strlen')}
          label="String length"
          required
          error={fieldError(errors, 'string_length')}
          help="1–254 bytes; Classic S7 adds the 2-byte string header."
        >
          <input
            id={id('strlen')}
            type="number"
            min={1}
            max={254}
            value={textValue(value.string_length)}
            onChange={(event) => onChange(setIntField(value, 'string_length', event.target.value))}
            placeholder="e.g. 20"
            className={monoInputCls}
          />
        </Field>
      )}

      <Field
        id={id('order')}
        label="Byte order"
        error={fieldError(errors, 'byte_order')}
        help="Applied to multi-byte values."
      >
        <select
          id={id('order')}
          value={textValue(value.byte_order) || 'big'}
          onChange={(event) => onChange(setTextField(value, 'byte_order', event.target.value))}
          className={inputCls}
        >
          <option value="big">Big-endian (high byte first)</option>
          <option value="little">Little-endian</option>
        </select>
      </Field>
    </div>
  );
};
