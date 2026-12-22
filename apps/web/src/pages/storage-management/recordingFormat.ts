/** A repeated KEEP tuple is one effective duration. Preserve distinct storage tiers. */
export function formatRetention(keep?: string | null, days?: number | null): string {
  const tiers = keep?.split(',').map((part) => part.trim());
  if (!tiers?.length || tiers.some((part) => !part)) return days == null ? 'Unknown' : days + 'd';
  return tiers.every((tier) => tier === tiers[0]) ? tiers[0] : tiers.join(' / ');
}

export function assetCaption(code?: string, name?: string): string {
  const compact = (text: string) => text.trim().toLowerCase().replace(/[ -]+/g, '');
  if (!code || !name) return code || name || '';
  return compact(code) === compact(name) ? code : code + ' · ' + name;
}

export function cadence(ms?: number | null): string {
  if (ms == null || !Number.isFinite(ms) || ms <= 0) return 'Unknown';
  if (ms % 60_000 === 0) return ms / 60_000 + ' min';
  return ms % 1000 === 0 ? ms / 1000 + ' s' : ms + ' ms';
}
