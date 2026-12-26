import React, { useState } from 'react';
import { LayoutGrid, List } from 'lucide-react';

type Layout = 'list' | 'grid';
type Catalog = 'models' | 'dashboards' | 'connections' | 'edges';

const modes = [
  { value: 'list', label: 'List', Icon: List },
  { value: 'grid', label: 'Grid', Icon: LayoutGrid },
] as const;

/** A display preference per catalog on this browser. No record IDs or filters are persisted. */
export function useCatalogLayout(catalog: Catalog, fallback: Layout = 'list') {
  const key = 'factorix.layout.' + catalog;
  const [layout, setLayout] = useState<Layout>(() => {
    try {
      const stored = window.localStorage.getItem(key);
      return stored === 'list' || stored === 'grid' ? stored : fallback;
    } catch {
      return fallback;
    }
  });

  function select(next: Layout) {
    setLayout(next);
    try {
      window.localStorage.setItem(key, next);
    } catch {
      // The switch still works when the browser blocks storage.
    }
  }

  return { layout, select };
}

export function CatalogLayoutToggle({ label, layout, select }: {
  label: string;
  layout: Layout;
  select: (next: Layout) => void;
}) {
  return (
    <div role="group" aria-label={label} className="inline-flex shrink-0 items-center gap-0.5 rounded-lg border border-fx-border bg-white p-0.5">
      {modes.map(({ value, label: text, Icon }) => (
        <button key={value} type="button" aria-pressed={layout === value} onClick={() => select(value)}
          title={text + ' view'} aria-label={text + ' view'}
          className={`inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-[12px] font-semibold transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-fx-ink ${layout === value
            ? 'bg-slate-100 text-fx-ink shadow-sm' : 'text-fx-muted hover:bg-fx-surface hover:text-fx-ink'}`}>
          <Icon size={15} aria-hidden="true" /><span className="hidden sm:inline">{text}</span>
        </button>
      ))}
    </div>
  );
}
