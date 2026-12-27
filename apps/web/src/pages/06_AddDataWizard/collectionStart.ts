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

export function collectionFieldHint(
  errors: ApiFieldError[], targets: Array<{ name: string; rows: Array<{ key: string }> }>,
): string {
  for (const error of errors) {
    const location = /^targets\[(\d+)\]\.items\[(\d+)\]/.exec(error.path);
    const target = location && targets[Number(location[1])];
    const row = target && target.rows[Number(location[2])];
    if (!target || !row) continue;
    const reason = error.code === 'DUPLICATE'
      ? 'This signal key already exists. Check Signals or choose a unique key in Map fields.'
      : error.message || 'Check the field address, type and settings in Map fields.';
    return target.name + ' / ' + row.key + '. ' + reason;
  }
  return '';
}
