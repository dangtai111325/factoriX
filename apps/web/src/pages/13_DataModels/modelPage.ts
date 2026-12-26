export function modelPage<T>(rows: T[], requested: number, size = 25) {
  if (!Number.isInteger(size) || size < 1) throw new Error('Page size must be a positive integer.');
  const count = Math.max(1, Math.ceil(rows.length / size));
  const page = Math.min(count - 1, Math.max(0, Number.isFinite(requested) ? Math.floor(requested) : 0));
  return { page, count, rows: rows.slice(page * size, (page + 1) * size) };
}
