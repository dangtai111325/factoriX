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
  monoInputCls,
  setIntField,
  setTextField,
  textValue,
} from './editorUi';

const FORBIDDEN_BIT_TYPES = new Set(['real', 'lreal', 'float32', 'float64', 'string']);

export const EthernetIpAddressEditor: React.FC<AddressEditorProps> = ({
  value,
  onChange,
  config,
  browse,
  onPickMany,
  errors,
}) => {
  const prefix = useId();
  const id = (key: string) => `${prefix}-${key}`;
  const tagPath = textValue(value.tag_path);
  const nativeType = textValue(value.native_type);
  const inlineArray = tagPath.trim().endsWith(']');
  const allowBit = nativeType !== '' && !FORBIDDEN_BIT_TYPES.has(nativeType);
  const capabilities = addressCapabilities('ethernet_ip', config);
  const canBrowse = Boolean(browse) && capabilities.canBrowse;

  const changeTagPath = (nextPath: string) => {
    let next = setTextField(value, 'tag_path', nextPath);
    if (nextPath.trim().endsWith(']')) next = clearFields(next, 'array_index');
    onChange(next);
  };

  const changeNativeType = (nextType: string) => {
    let next = setTextField(value, 'native_type', nextType);
    if (FORBIDDEN_BIT_TYPES.has(nextType)) next = clearFields(next, 'bit_offset');
    onChange(next);
  };

  const pickSingle = (address: Record<string, unknown>) => {
    onChange(mergeProtocolAddress('ethernet_ip', value, address));
  };

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field
          id={id('tag')}
          label="Tag path"
          required
          error={fieldError(errors, 'tag_path')}
          help="Logix symbolic tag, e.g. MotorSpeed or Program:MainProgram.MotorSpeed."
          className="sm:col-span-2"
        >
          <input
            id={id('tag')}
            type="text"
            value={tagPath}
            onChange={(event) => changeTagPath(event.target.value)}
            placeholder="Program:MainProgram.MotorSpeed"
            className={monoInputCls}
          />
        </Field>

        <Field
          id={id('array')}
          label="Array index (optional)"
          error={fieldError(errors, 'array_index')}
          help={inlineArray ? 'Inline array index detected in the tag path.' : 'Use inline Tag[0] or this field, not both.'}
        >
          <input
            id={id('array')}
            type="number"
            min={0}
            max={4294967295}
            disabled={inlineArray}
            value={textValue(value.array_index)}
            onChange={(event) => onChange(setIntField(value, 'array_index', event.target.value))}
            placeholder="e.g. 0"
            className={monoInputCls}
          />
        </Field>

        <NativeTypeSelect
          id={id('native')}
          protocol="ethernet_ip"
          value={nativeType}
          onChange={changeNativeType}
          error={fieldError(errors, 'native_type')}
          help="Discovered from Browse when available; override only when needed."
        />

        {allowBit && (
          <Field
            id={id('bit')}
            label="Bit selector (optional)"
            error={fieldError(errors, 'bit_offset')}
            help="0–63 within an integer tag."
          >
            <input
              id={id('bit')}
              type="number"
              min={0}
              max={63}
              value={textValue(value.bit_offset)}
              onChange={(event) => onChange(setIntField(value, 'bit_offset', event.target.value))}
              placeholder="0–63"
              className={monoInputCls}
            />
          </Field>
        )}
      </div>

      {canBrowse && browse && (
        <BrowsePanel
          protocol="ethernet_ip"
          browse={browse}
          onPick={pickSingle}
          onPickMany={onPickMany}
          buttonLabel="Browse controller tags"
        />
      )}
    </div>
  );
};
