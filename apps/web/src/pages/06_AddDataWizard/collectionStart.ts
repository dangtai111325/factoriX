import type { ApiFieldError } from '../../api/client';

export interface CollectionReceipt {
  request_id: string;
  resource_id: string;
  job_id: string;
  count: number;
  counts: number[];
}

export function collectionRequestId(previous?: string): string {
  if (previous) return previous;
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (n) => n.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

export function verifyCollectionReceipt(receipt: CollectionReceipt, requestId: string, expected?: number[]): void {
  if (receipt?.request_id !== requestId || !receipt.job_id || !receipt.resource_id ||
    !Array.isArray(receipt.counts) || receipt.counts.length === 0 ||
    !receipt.counts.every((n) => Number.isInteger(n) && n > 0) ||
    receipt.counts.reduce((total, n) => total + n, 0) !== receipt.count ||
    (expected && JSON.stringify(receipt.counts) !== JSON.stringify(expected))) {
    throw new Error('The collection receipt could not be verified.');
  }
}

export type FieldCell = 'key' | 'unit' | 'type' | 'address';

export function fieldEditorId(rowId: string, cell: FieldCell): string {
  return `mapping-${cell}-${rowId}`;
}

export function collectionFieldIssue(
  errors: ApiFieldError[], targets: Array<{ name: string; rows: Array<{ id: string; key: string }> }>,
) {
  for (const error of errors) {
    const location = /^targets\[(\d+)\]\.items\[(\d+)\](?:\.(\w+)|$)/.exec(error.path);
    if (!location) continue;
    const target = targets[Number(location[1])];
    const row = target?.rows[Number(location[2])];
    if (!row) continue;
    const duplicate = error.code === 'DUPLICATE';
    const reason = duplicate
      ? 'This signal key already exists. Check Signals or choose a unique key in Map fields.'
      : error.message || 'Check the field address, type and settings in Map fields.';
    const cell: FieldCell = duplicate || location[3] === 'key' ? 'key'
      : location[3] === 'unit' ? 'unit' : location[3] === 'data_type' ? 'type' : 'address';
    // A rewrite has a distinct key/address. Never direct the operator to change the base asset for it.
    return {
      message: target.name + ' / ' + row.key + '. ' + reason,
      editor: location[1] === '0' ? { id: row.id, key: row.key, cell } : undefined,
    };
  }
  return undefined;
}
