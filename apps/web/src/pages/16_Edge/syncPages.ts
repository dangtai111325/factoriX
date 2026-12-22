import { api } from '../../api/client';

export async function readPages<T>(url: string, signal?: AbortSignal) {
  const rows: T[] = [];
  const seen = new Set<string>();
  let cursor = '';
  do {
    const page: { items: T[]; next_cursor?: string | null } = await api(url + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''), { signal });
    rows.push(...page.items);
    cursor = page.next_cursor || '';
    if (seen.has(cursor)) throw new Error('Source list did not advance. Refresh and try again.');
    seen.add(cursor);
  } while (cursor);
  return rows;
}
