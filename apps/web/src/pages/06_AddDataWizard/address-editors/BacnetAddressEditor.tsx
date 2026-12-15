import React, { useId } from 'react';
import type { AddressEditorProps } from './types';
import {
  BACNET_OBJECT_LABELS,
  BACNET_OBJECT_TYPES,
  BACNET_PROPERTIES,
  BACNET_PROPERTY_LABELS,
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
  textValue,
} from './editorUi';

export const BacnetAddressEditor: React.FC<AddressEditorProps> = ({
  value,
  onChange,
  config,
  browse,
  onPickMany,
  errors,
}) => {
  const prefix = useId();
  const id = (key: string) => `${prefix}-${key}`;
  const objectType = textValue(value.object_type) || 'analog-input';
  const property = textValue(value.property) || 'present-value';
  const nativeType = textValue(value.native_type);
  const capabilities = addressCapabilities('bacnet_ip', config);
  const canBrowse = Boolean(browse) && capabilities.canBrowse;

  const changeNativeType = (nextType: string) => {
    if (nextType === '') onChange(clearFields(value, 'native_type'));
    else onChange({ ...value, native_type: nextType });
  };

  const pickSingle = (address: Record<string, unknown>) => {
    onChange(mergeProtocolAddress('bacnet_ip', value, address));
  };

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field id={id('object-type')} label="Object type" required error={fieldError(errors, 'object_type')}>
          <select
            id={id('object-type')}
            value={objectType}
            onChange={(event) => onChange({ ...value, object_type: event.target.value })}
            className={inputCls}
          >
            {BACNET_OBJECT_TYPES.map((item) => (
              <option key={item} value={item}>
                {BACNET_OBJECT_LABELS[item] || item}
              </option>
            ))}
          </select>
        </Field>

        <Field
          id={id('instance')}
          label="Object instance"
          required
          error={fieldError(errors, 'object_instance')}
          help="0–4194302 within the remote device."
        >
          <input
            id={id('instance')}
            type="number"
            min={0}
            max={4194302}
            value={textValue(value.object_instance)}
            onChange={(event) => onChange(setIntField(value, 'object_instance', event.target.value))}
            placeholder="e.g. 1"
            className={monoInputCls}
          />
        </Field>

        <Field id={id('property')} label="Property" required error={fieldError(errors, 'property')}>
          <select
            id={id('property')}
            value={property}
            onChange={(event) => onChange({ ...value, property: event.target.value })}
            className={inputCls}
          >
            {BACNET_PROPERTIES.map((item) => (
              <option key={item} value={item}>
                {BACNET_PROPERTY_LABELS[item] || item}
              </option>
            ))}
          </select>
        </Field>

        <Field
          id={id('array-index')}
          label="Array index (optional)"
          error={fieldError(errors, 'array_index')}
          help="Unsigned 32-bit array element index."
        >
          <input
            id={id('array-index')}
            type="number"
            min={0}
            max={4294967295}
            value={textValue(value.array_index)}
            onChange={(event) => onChange(setIntField(value, 'array_index', event.target.value))}
            placeholder="e.g. 0"
            className={monoInputCls}
          />
        </Field>

        <NativeTypeSelect
          id={id('native')}
          protocol="bacnet_ip"
          value={nativeType}
          onChange={changeNativeType}
          optional
          optionalLabel="Auto (from property metadata)"
          error={fieldError(errors, 'native_type')}
          help="Override only when property metadata is insufficient."
          className="sm:col-span-2"
        />
      </div>

      {canBrowse && browse && (
        <BrowsePanel
          protocol="bacnet_ip"
          browse={browse}
          onPick={pickSingle}
          onPickMany={onPickMany}
          buttonLabel="Browse BACnet objects"
        />
      )}
    </div>
  );
};
