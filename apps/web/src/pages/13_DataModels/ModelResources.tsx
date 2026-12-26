import React from 'react';

/** Keep fleet-wide models scannable without hiding names behind a hover target. */
export function ModelResources({ names }: { names: readonly string[] }) {
  if (!names.length) return <>—</>;
  const text = names.join(', ');
  if (names.length <= 2 && text.length <= 42) {
    return <span className="[overflow-wrap:anywhere]">{text}</span>;
  }
  return (
    <details className="min-w-0 max-w-full">
      <summary className="cursor-pointer font-semibold text-fx-ink hover:underline focus-visible:outline-fx-ink">
        {names.length} {names.length === 1 ? 'resource' : 'resources'}
      </summary>
      <div className="mt-1 max-h-44 max-w-sm overflow-y-auto [overflow-wrap:anywhere]" tabIndex={0}>
        {text}
      </div>
    </details>
  );
}
