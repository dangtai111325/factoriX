import React, { useId } from 'react';
import type { AddressEditorProps } from './types';
import {
  FINS_AREA_LABELS,
  FINS_AREAS,
} from './addressModel';
import {
  Field,
  NativeTypeSelect,
  clearFields,
  fieldError,
  inputCls,
  monoInputCls,
  setIntField,
  textValue,
} from './editorUi';

const FINS_WORD_COUNT: Record<string, number> = {
  int16: 1, uint16: 1,
  int32: 2, uint32: 2, float32: 2,
  int64: 4, uint64: 4, float64: 4,
};

export const FinsAddressEditor: React.FC<AddressEditorProps> = ({ value, onChange, errors }) => {
  const prefix = useId();
  const id = (key: string) => `${prefix}-${key}`;
  const area = textValue(value.memory_area) || 'D';
  const nativeType = textValue(value.native_type);
  const isBool = nativeType === 'bool';
  const isString = nativeType === 'string';
  const stringLength = typeof value.string_length === 'number'
    ? value.string_length
    : Number.parseInt(textValue(value.string_length), 10);
  const wordCount = isString
    ? Number.isInteger(stringLength) && stringLength > 0 ? Math.ceil(stringLength / 2) : null
    : isBool ? 1 : FINS_WORD_COUNT[nativeType] ?? null;

  const changeNativeType = (nextType: string) => {
    let next: Record<string, unknown> = { ...value, native_type: nextType };
    if (nextType === 'bool') {
      next = clearFields(next, 'string_length');
      if (next.bit_offset === undefined) next.bit_offset = 0;
    } else if (nextType === 'string') {
      next = clearFields(next, 'bit_offset');
      if (next.string_length === undefined) next.string_length = 16;
    } else {
      next = clearFields(next, 'bit_offset', 'string_length');
    }
    onChange(next);
  };

  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
      <Field id={id('area')} label="Memory area" required error={fieldError(errors, 'memory_area')}>
        <select
          id={id('area')}
          value={area}
          onChange={(event) => onChange({ ...value, memory_area: event.target.value })}
          className={inputCls}
        >
          {FINS_AREAS.map((item) => (
            <option key={item} value={item}>
              {FINS_AREA_LABELS[item]}
            </option>
          ))}
        </select>
      </Field>

      <Field
        id={id('word')}
        label="Word address"
        required
        error={fieldError(errors, 'word_address')}
        help="0–65535; word-based addressing, 32-bit values span two words."
      >
        <input
          id={id('word')}
          type="number"
          min={0}
          max={65535}
          value={textValue(value.word_address)}
          onChange={(event) => onChange(setIntField(value, 'word_address', event.target.value))}
          placeholder="e.g. 100"
          className={monoInputCls}
        />
      </Field>

      <NativeTypeSelect
        id={id('native')}
        protocol="omron_fins"
        value={nativeType}
        onChange={changeNativeType}
        error={fieldError(errors, 'native_type')}
        help={wordCount !== null ? `Reads ${wordCount} word${wordCount === 1 ? '' : 's'}.` : undefined}
      />

      {isBool && (
        <Field
          id={id('bit')}
          label="Bit offset"
          required
          error={fieldError(errors, 'bit_offset')}
          help="0–15 within the addressed word."
        >
          <input
            id={id('bit')}
            type="number"
            min={0}
            max={15}
            value={textValue(value.bit_offset)}
            onChange={(event) => onChange(setIntField(value, 'bit_offset', event.target.value))}
            placeholder="0–15"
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
          help="1–256 bytes."
        >
          <input
            id={id('strlen')}
            type="number"
            min={1}
            max={256}
            value={textValue(value.string_length)}
            onChange={(event) => onChange(setIntField(value, 'string_length', event.target.value))}
            placeholder="e.g. 16"
            className={monoInputCls}
          />
        </Field>
      )}

      <Field
        id={id('word-order')}
        label="Word order"
        error={fieldError(errors, 'word_order')}
        help="Applied to 32/64-bit values."
      >
        <select
          id={id('word-order')}
          value={textValue(value.word_order) || 'ABCD'}
          onChange={(event) => onChange({ ...value, word_order: event.target.value })}
          className={inputCls}
        >
          <option value="ABCD">ABCD (high word first)</option>
          <option value="CDAB">CDAB (word-swapped)</option>
        </select>
      </Field>
    </div>
  );
};
