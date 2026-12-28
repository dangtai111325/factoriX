import { countLabel } from '../../../lib/countLabel';
import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { Button } from '../../../components/common/Button';
import { Card } from '../../../components/common/Card';
import { ModalPortal } from '../../../components/modals/ModalPortal';
import { useDialogA11y } from '../../../components/modals/useDialogA11y';
import { PROTOCOL_LABEL } from '../../../lib/protocols';
import type { ConfigureAddressModalProps } from './types';
import {
  addressCapabilities,
  addressSummary,
  defaultAddress,
  isAddressProtocol,
  isGenericCipProfile,
  normalizeAddress,
  validateAddress,
} from './addressModel';
import { QuickParseBar } from './editorUi';
import { S7AddressEditor } from './S7AddressEditor';
import { MitsubishiAddressEditor } from './MitsubishiAddressEditor';
import { EthernetIpAddressEditor } from './EthernetIpAddressEditor';
import { FinsAddressEditor } from './FinsAddressEditor';
import { AdsAddressEditor } from './AdsAddressEditor';
import { BacnetAddressEditor } from './BacnetAddressEditor';
import { SqlColumnAddressEditor } from './SqlColumnAddressEditor';

function signatureOf(address: Record<string, unknown> | null | undefined): string {
  try {
    return JSON.stringify(address || {});
  } catch {
    return '';
  }
}

/** Draft starts from the protocol/profile defaults and never exposes selectors of the other CIP profile. */
function buildDraft(
  protocol: ConfigureAddressModalProps['protocol'],
  address: Record<string, unknown> | null | undefined,
  config?: Record<string, unknown>,
): Record<string, unknown> {
  const draft: Record<string, unknown> = { ...defaultAddress(protocol, config), ...(address || {}) };
  if (protocol === 'ethernet_ip') {
    if (isGenericCipProfile(config)) {
      delete draft.tag_path;
      delete draft.array_index;
      draft.address_mode = 'cip_object';
    } else if (draft.address_mode === 'cip_object') {
      delete draft.address_mode;
      delete draft.class_id;
      delete draft.instance_id;
      delete draft.attribute_id;
      delete draft.byte_offset;
      delete draft.string_length;
    }
  }
  return draft;
}

export const ConfigureAddressModal: React.FC<ConfigureAddressModalProps> = ({
  open,
  protocol,
  address,
  onClose,
  onSave,
  config,
  browse,
  onPickMany,
  sqlColumns,
}) => {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const structured = isAddressProtocol(protocol);
  const profileKey = isGenericCipProfile(config) ? 'generic_cip' : 'logix';
  const signature = useMemo(() => signatureOf(address), [address]);
  const [draft, setDraft] = useState<Record<string, unknown>>(() => buildDraft(protocol, address, config));

  useEffect(() => {
    if (!open) return;
    setDraft(buildDraft(protocol, address, config));
    // Reset only when the modal opens or a different stored address/protocol/profile is supplied.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, protocol, signature, profileKey]);

  useDialogA11y(open, dialogRef, onClose);

  const validation = useMemo(() => validateAddress(protocol, draft), [protocol, draft]);
  const summary = useMemo(() => addressSummary(protocol, draft), [protocol, draft]);
  const capabilities = useMemo(() => addressCapabilities(protocol, config), [protocol, config]);

  if (!open) return null;

  const modalTitle = PROTOCOL_LABEL[protocol as keyof typeof PROTOCOL_LABEL] || String(protocol);

  const handleSave = () => {
    if (!structured) return;
    const normalized = normalizeAddress(protocol, draft);
    const checked = validateAddress(protocol, normalized);
    if (!checked.ok) return;
    onSave(checked.address);
    onClose();
  };

  const handlePickMany = onPickMany
    ? (addresses: Record<string, unknown>[]) => {
        onPickMany(addresses);
        onClose();
      }
    : undefined;

  const editorProps = {
    value: draft,
    onChange: setDraft,
    config,
    browse: browse && capabilities.canBrowse ? browse : undefined,
    onPickMany: handlePickMany,
    sqlColumns: capabilities.canQueryPreview ? sqlColumns : undefined,
    errors: validation.errors,
  };

  const renderEditor = () => {
    switch (protocol) {
      case 'siemens_s7':
        return <S7AddressEditor {...editorProps} />;
      case 'mitsubishi_mc':
        return <MitsubishiAddressEditor {...editorProps} />;
      case 'ethernet_ip':
        return <EthernetIpAddressEditor {...editorProps} />;
      case 'omron_fins':
        return <FinsAddressEditor {...editorProps} />;
      case 'beckhoff_ads':
        return <AdsAddressEditor {...editorProps} />;
      case 'bacnet_ip':
        return <BacnetAddressEditor {...editorProps} />;
      case 'sql_database':
        return <SqlColumnAddressEditor {...editorProps} />;
      default:
        return (
          <p className="text-[12px] text-[#657794]">
            This protocol does not use a structured address editor; configure it in the inline field row.
          </p>
        );
    }
  };

  return (
    <ModalPortal>
      <div
        className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50"
        onMouseDown={(event) => {
          if (event.target === event.currentTarget) onClose();
        }}
      >
        <div
          ref={dialogRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby={titleId}
          tabIndex={-1}
          className="w-full max-w-2xl max-h-[calc(100vh-2rem)] flex outline-none"
        >
          <Card className="w-full p-0 bg-white border border-slate-300 shadow-2xl flex flex-col min-h-0">
            <div className="px-5 py-3.5 border-b border-[#E3EAF3] flex items-start justify-between gap-3">
              <div className="min-w-0">
                <h3 id={titleId} className="text-[14px] font-bold text-[#111B37]">
                  Configure address
                </h3>
                <p className="text-[12px] text-[#657794] mt-0.5">
                  <span className="font-semibold text-[#334568]">{modalTitle}</span>
                  <span> · set the native source address; field metadata stays in the field row.</span>
                </p>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={onClose}
                aria-label="Close address editor"
                icon={<X className="w-4 h-4" />}
              />
            </div>

            <div className="p-5 overflow-y-auto min-h-0 space-y-4">
              {structured && <QuickParseBar protocol={protocol} value={draft} onChange={setDraft} config={config} />}

              {renderEditor()}

              {structured && (
                <div className="rounded-lg border border-[#E3EAF3] bg-[#F9FAFD] px-3 py-2.5 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[11px] font-semibold uppercase tracking-wide text-[#657794]">
                      Canonical address
                    </span>
                    <span className={validation.ok ? 'fx-badge fx-badge-good' : 'fx-badge fx-badge-error'}>
                      {validation.ok ? 'Valid' : 'Needs attention'}
                    </span>
                  </div>
                  <p
                    className="font-mono text-[13px] font-semibold text-[#111B37] break-all min-h-[18px]"
                    aria-live="polite"
                  >
                    {summary || '—'}
                  </p>
                  {!validation.ok && validation.errors.length > 0 && (
                    <ul role="alert" className="text-[11px] text-red-600 space-y-0.5 pt-0.5">
                      {validation.errors.slice(0, 4).map((item, index) => (
                        <li key={`${item.path}-${item.code}-${index}`}>{item.message}</li>
                      ))}
                      {validation.errors.length > 4 && (
                        <li>…and {countLabel(validation.errors.length - 4, 'more issue')}.</li>
                      )}
                    </ul>
                  )}
                </div>
              )}
            </div>

            <div className="px-5 py-3 border-t border-[#E3EAF3] flex justify-end gap-2">
              <Button type="button" variant="outline" size="sm" onClick={onClose}>
                Cancel
              </Button>
              {structured && (
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  disabled={!validation.ok}
                  onClick={handleSave}
                >
                  Save address
                </Button>
              )}
            </div>
          </Card>
        </div>
      </div>
    </ModalPortal>
  );
};
