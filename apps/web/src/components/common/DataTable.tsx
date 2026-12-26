import React from 'react';
import { Button } from './Button';

export function TableFrame({ label, children, minWidth = 0 }: {
  label: string; children: React.ReactNode; minWidth?: number;
}) {
  return <div className="overflow-x-auto">
    <table aria-label={label} className="w-full text-left text-[13px]" style={{ minWidth }}>{children}</table>
  </div>;
}

export type TableColumn<T> = { key: string; label: string; render: (row: T) => React.ReactNode; className?: string };
export function DataTable<T>({ label, rows, columns, rowKey, minWidth = 0 }: {
  label: string; rows: T[]; columns: TableColumn<T>[]; rowKey: (row: T) => React.Key; minWidth?: number;
}) {
  return <TableFrame label={label} minWidth={minWidth}>
    <thead className="bg-[#F8FAFC] text-[12px] uppercase tracking-wide text-fx-muted">
      <tr>{columns.map(column => <th key={column.key} scope="col" className={'px-3 py-2 font-bold ' + (column.className || '')}>{column.label}</th>)}</tr>
    </thead>
    <tbody className="divide-y divide-slate-100">
      {rows.map(row => <tr key={rowKey(row)} className="text-[#334568] hover:bg-[#F8FAFC]">
        {columns.map(column => <td key={column.key} className={'px-3 py-2 align-middle ' + (column.className || '')}>{column.render(row)}</td>)}
      </tr>)}
    </tbody>
  </TableFrame>;
}

export function TablePagination({ page, count, onPage }: { page: number; count: number; onPage: (page: number) => void }) {
  return <nav aria-label="Table pages" className="flex flex-wrap items-center justify-end gap-3 py-2 text-[13px] text-fx-muted">
    <Button type="button" variant="outline" size="sm" disabled={page <= 0} onClick={() => onPage(page - 1)}>Previous</Button>
    <span aria-live="polite">Page {page + 1} of {count}</span>
    <Button type="button" variant="outline" size="sm" disabled={page + 1 >= count} onClick={() => onPage(page + 1)}>Next</Button>
  </nav>;
}
