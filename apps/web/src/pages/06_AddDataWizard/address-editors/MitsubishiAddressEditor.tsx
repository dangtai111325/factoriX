import React, { useId } from 'react';
import type { AddressEditorProps } from './types';
import {
  MC_BIT_DEVICES,
  MC_CODE_LABELS,
  MC_DEVICE_CODES,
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

const MC_WORD_COUNT: Record<string, number> = {
  int16: 1, uint16: 1,
  int32: 2, uint32: 2, float32: 2,
  int64: 4, uint64: 4, float64: 4,
};

export const MitsubishiAddressEditor: React.FC<AddressEditorProps> = ({ value, onChange, errors }) => {
  const prefix = useId();
  const id = (key: string) => `${prefix}-${key}`;
  const deviceCode = textValue(value.device_code) || 'D';
  const radix = textValue(value.device_radix) || 'decimal';
  const nativeType = textValue(value.native_type);
  const bitDevice = MC_BIT_DEVICES.has(deviceCode);
  const isBool = nativeType === 'bool';
  const isString = nativeType === 'string';

  const rawDeviceNumber = value.device_number;
  const deviceNumberText =
    typeof rawDeviceNumber === 'number'
      ? radix === 'hex' ? rawDeviceNumber.toString(16).toUpperCase() : String(rawDeviceNumber)
      : textValue(rawDeviceNumber);

  const stringLength = typeof value.string_length === 'number'
    ? value.string_length
    : Number.parseInt(textValue(value.string_length), 10);
  const wordCount = bitDevice
    ? 1
    : isString
      ? Number.isInteger(stringLength) && stringLength > 0 ? Math.ceil(stringLength / 2) : null
      : MC_WORD_COUNT[nativeType] ?? null;

  const changeCode = (nextCode: string) => {
    let next: Record<string, unknown> = { ...value, device_code: nextCode };
    if (MC_BIT_DEVICES.has(nextCode)) {
      next = { ...next, native_type: 'bool' };
      next = clearFields(next, 'bit_offset', 'string_length');
    } else if (next.native_type === 'bool' && next.bit_offset === undefined) {
      next = { ...next, bit_offset: 0 };
    }
    onChange(next);
  };

  const changeRadix = (nextRadix: string) => {
    onChange({ ...value, device_radix: nextRadix });
  };

  const changeNativeType = (nextType: string) => {
    let next: Record<string, unknown> = { ...value, native_type: nextType };
    if (bitDevice) {
      if (nextType !== 'bool') return;
      next = clearFields(next, 'bit_offset', 'string_length');
    } else if (nextType === 'bool') {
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

  const changeDeviceNumber = (raw: string) => {
    const next = { ...value };
    if (raw === '') delete next.device_number;
    else next.device_number = raw;
    onChange(next);
  };

  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
      <Field id={id('code')} label="Device code" required error={fieldError(errors, 'device_code')}>
        <select
          id={id('code')}
          value={deviceCode}
          onChange={(event) => changeCode(event.target.value)}
          className={inputCls}
        >
          {MC_DEVICE_CODES.map((code) => (
            <option key={code} value={code}>
              {MC_CODE_LABELS[code]}
            </option>
          ))}
        </select>
      </Field>

      <Field
        id={id('radix')}
        label="Address radix"
        required
        error={fieldError(errors, 'device_radix')}
        help={radix === 'hex' ? 'Hexadecimal digits are accepted (optional 0x prefix or h suffix).' : 'Decimal device numbering.'}
      >
        <select
          id={id('radix')}
          value={radix}
          onChange={(event) => changeRadix(event.target.value)}
          className={inputCls}
        >
          <option value="decimal">Decimal</option>
          <option value="hex">Hex</option>
        </select>
      </Field>

      <Field
        id={id('number')}
        label={radix === 'hex' ? 'Device number (hex)' : 'Device number (decimal)'}
        required
        error={fieldError(errors, 'device_number')}
        help="3E address range 0–0xFFFFFF."
      >
        <input
          id={id('number')}
          type="text"
          inputMode={radix === 'hex' ? 'text' : 'numeric'}
          value={deviceNumberText}
          onChange={(event) => changeDeviceNumber(event.target.value)}
          placeholder={radix === 'hex' ? 'e.g. 1F or 0x1F' : 'e.g. 100'}
          className={monoInputCls}
        />
      </Field>

      <NativeTypeSelect
        id={id('native')}
        protocol="mitsubishi_mc"
        value={bitDevice ? 'bool' : nativeType}
        onChange={changeNativeType}
        options={bitDevice ? ['bool'] : undefined}
        labels={bitDevice ? { bool: 'BOOL (bit device)' } : undefined}
        error={fieldError(errors, 'native_type')}
        help={wordCount !== null ? `Reads ${wordCount} word${wordCount === 1 ? '' : 's'}.` : undefined}
      />

      {!bitDevice && isBool && (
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

      {!bitDevice && isString && (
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

      {!bitDevice && (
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
      )}
    </div>
  );
};
