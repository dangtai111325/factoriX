import React, { useId } from 'react';
import type { AddressEditorProps } from './types';
import {
  CIP_NATIVE_LABELS,
  addressCapabilities,
  isGenericCipProfile,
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
  const genericCip = isGenericCipProfile(config);
  const tagPath = textValue(value.tag_path);
  const nativeType = textValue(value.native_type);
  const inlineArray = tagPath.trim().endsWith(']');
  const allowBit = nativeType !== '' && !FORBIDDEN_BIT_TYPES.has(nativeType);
  const isString = nativeType === 'string';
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

  const cipBase = () => clearFields({ ...value, address_mode: 'cip_object' }, 'tag_path', 'array_index');

  const changeCipNativeType = (nextType: string) => {
    let next = setTextField(cipBase(), 'native_type', nextType);
    if (nextType === '' || FORBIDDEN_BIT_TYPES.has(nextType)) next = clearFields(next, 'bit_offset');
    if (nextType !== 'string') next = clearFields(next, 'string_length');
    onChange(next);
  };

  const pickSingle = (address: Record<string, unknown>) => {
    const isObjectAddress = address.address_mode === 'cip_object';
    if (genericCip !== isObjectAddress) return;
    onChange(mergeProtocolAddress('ethernet_ip', value, address));
  };

  if (genericCip) {
    return (
      <div className="space-y-3">
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <Field
            id={id('class')}
            label="Class ID"
            required
            error={fieldError(errors, 'class_id')}
            help="1–65535; hex accepted (0x04)."
          >
            <input
              id={id('class')}
              type="text"
              inputMode="numeric"
              value={textValue(value.class_id)}
              onChange={(event) => onChange(setTextField(cipBase(), 'class_id', event.target.value))}
              placeholder="e.g. 4 or 0x04"
              className={monoInputCls}
            />
          </Field>

          <Field
            id={id('instance')}
            label="Instance ID"
            required
            error={fieldError(errors, 'instance_id')}
            help="0–65535; hex accepted (0x64)."
          >
            <input
              id={id('instance')}
              type="text"
              inputMode="numeric"
              value={textValue(value.instance_id)}
              onChange={(event) => onChange(setTextField(cipBase(), 'instance_id', event.target.value))}
              placeholder="e.g. 100 or 0x64"
              className={monoInputCls}
            />
          </Field>

          <Field
            id={id('attribute')}
            label="Attribute ID"
            required
            error={fieldError(errors, 'attribute_id')}
            help="1–65535; hex accepted (0x03)."
          >
            <input
              id={id('attribute')}
              type="text"
              inputMode="numeric"
              value={textValue(value.attribute_id)}
              onChange={(event) => onChange(setTextField(cipBase(), 'attribute_id', event.target.value))}
              placeholder="e.g. 3 or 0x03"
              className={monoInputCls}
            />
          </Field>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <Field
            id={id('offset')}
            label="Byte offset (optional)"
            error={fieldError(errors, 'byte_offset')}
            help="0–4096 bytes into the returned attribute data; empty starts at 0."
          >
            <input
              id={id('offset')}
              type="number"
              min={0}
              max={4096}
              value={textValue(value.byte_offset)}
              onChange={(event) => onChange(setIntField(cipBase(), 'byte_offset', event.target.value))}
              placeholder="e.g. 0"
              className={monoInputCls}
            />
          </Field>

          <NativeTypeSelect
            id={id('native')}
            protocol="ethernet_ip"
            value={nativeType}
            onChange={changeCipNativeType}
            error={fieldError(errors, 'native_type')}
            labels={CIP_NATIVE_LABELS}
            help="Attribute data type decoded little-endian; override only when needed."
          />

          {allowBit && (
            <Field
              id={id('bit')}
              label="Bit selector (optional)"
              error={fieldError(errors, 'bit_offset')}
              help="0–63 within an integer attribute."
            >
              <input
                id={id('bit')}
                type="number"
                min={0}
                max={63}
                value={textValue(value.bit_offset)}
                onChange={(event) => onChange(setIntField(cipBase(), 'bit_offset', event.target.value))}
                placeholder="0–63"
                className={monoInputCls}
              />
            </Field>
          )}

          {isString && (
            <Field
              id={id('strlen')}
              label="String length (optional)"
              error={fieldError(errors, 'string_length')}
              help="1–256 bytes; empty reads a SHORT_STRING prefix."
            >
              <input
                id={id('strlen')}
                type="number"
                min={1}
                max={256}
                value={textValue(value.string_length)}
                onChange={(event) => onChange(setIntField(cipBase(), 'string_length', event.target.value))}
                placeholder="e.g. 16"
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
            buttonLabel="Browse CIP identity attributes"
          />
        )}
      </div>
    );
  }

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
