import React from 'react';
import { CircleCheck, Info } from 'lucide-react';
import type { DashboardDocument } from '../../../features/dashboard/types';

/** A structural check cannot establish that a live reading exists. */
export function ValidationSummary({ doc, imported = false }: { doc: DashboardDocument; imported?: boolean }) {
  const objects = doc.objects ?? [];
  const owners = [...doc.widgets, ...objects];
  const count = owners.reduce((n, owner) => n + (owner.bindings?.length ?? 0), 0);
  const canvas = doc.settings.layout_mode === 'canvas';
  if (!owners.length) {
    return <p role="status" className="text-[13px] text-slate-700">This draft is empty. Add {canvas ? 'a symbol' : 'a panel'} before publishing.</p>;
  }
  if (canvas && !doc.widgets.length && !count) {
    const hasSymbol = objects.some(o => o.kind === 'symbol' || (o.kind === 'image' && o.custom_symbol_id));
    return (
      <div role="status" className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-[13px] text-amber-950">
        <p className="flex items-center gap-2 font-semibold">
          <Info className="h-4 w-4 shrink-0" aria-hidden="true" />
          Static drawing · No live data sources connected
        </p>
        <p className="mt-1">{imported ? 'Open in Studio to connect this drawing to a live source.'
          : 'The layout passed validation. No source bindings were available to check.'}</p>
        <p className="mt-2">
          {hasSymbol ? 'Select a symbol' : 'Add and select a symbol'} and open <strong>Live data</strong> in the inspector.
          Choose <strong>+ Source</strong> and pick a signal or model field. Select a reading to display or use <strong>Add property</strong> to drive a visual rule.
        </p>
        <p className="mt-1">{imported ? 'Validate the draft' : 'Validate again'}, then check the value, time and quality in Preview.</p>
      </div>
    );
  }
  return (
    <div role="status" className="space-y-1 text-[13px]">
      <p className="flex items-center gap-2 text-emerald-800">
        <CircleCheck className="h-4 w-4 shrink-0" aria-hidden="true" />
        {imported ? 'No import warnings.' : 'Draft checks passed.'}
      </p>
      <p className="text-slate-700">
        {imported && 'Open in Studio to validate the draft. '}
        {count ? `${count} source binding${count === 1 ? '' : 's'} ${imported ? 'imported' : 'checked'}. Verify live values, timestamps and quality in Preview.`
          : 'No direct source bindings to check. Review panel settings in Preview.'}
      </p>
    </div>
  );
}
