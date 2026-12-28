/** English count with an optional irregular plural or verb phrase. */
export function countLabel(count: number, singular: string, plural = singular + 's'): string {
  return `${count} ${count === 1 ? singular : plural}`;
}
