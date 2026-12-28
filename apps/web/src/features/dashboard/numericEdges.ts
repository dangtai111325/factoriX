/** Mirror the registry constraints for the two numeric edge editors. */
export function edgeListIssue(values: unknown, magnitude: boolean): string | null {
  if (!Array.isArray(values) || values.length > 101 || !values.every(Number.isFinite)) {
    return 'Enter up to 101 finite numbers, separated by commas.';
  }
  if (values.length === 0) return null;
  if (magnitude && (values.length < 2 || values[0] < 0)) return 'Use at least two nonnegative edges.';
  if (!magnitude && values.length < 3) return 'Use at least three edges.';
  return values.some((v, i) => i > 0 && v <= values[i - 1]) ? 'Enter edges in strictly increasing order.' : null;
}

export function parseEdgeList(text: string, magnitude: boolean) {
  const values = text.trim() ? text.split(',').map(part => {
    const n = part.trim();
    return /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(n) ? Number(n) : NaN;
  }) : [];
  const error = edgeListIssue(values, magnitude);
  return { error, values: error ? null : values };
}
