import { useState } from 'react'
import {
  flexRender, getCoreRowModel, getSortedRowModel, useReactTable,
  type ColumnDef, type SortingState,
} from '@tanstack/react-table'

/** Dense, sortable terminal table (TanStack Table). Values are rendered as given. */
export function DataTable<T>({ data, columns, empty = 'No rows.', maxHeight = 420 }: {
  data: T[]; columns: ColumnDef<T, any>[]; empty?: string; maxHeight?: number
}) {
  const [sorting, setSorting] = useState<SortingState>([])
  const table = useReactTable({
    data, columns, state: { sorting }, onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(), getSortedRowModel: getSortedRowModel(),
  })
  if (!data.length) return <div className="py-3 text-xs text-term-dim">{empty}</div>
  return (
    <div className="overflow-auto" style={{ maxHeight }}>
      <table className="w-full border-collapse text-xs">
        <thead className="sticky top-0 z-10 bg-term-panel2">
          {table.getHeaderGroups().map((hg) => (
            <tr key={hg.id}>
              {hg.headers.map((h) => (
                <th key={h.id} onClick={h.column.getToggleSortingHandler()}
                    className="cursor-pointer select-none whitespace-nowrap border-b border-term-line px-2 py-1.5 text-left text-[10px] font-semibold uppercase tracking-wider text-term-dim hover:text-term-amber">
                  {flexRender(h.column.columnDef.header, h.getContext())}
                  {{ asc: ' ▲', desc: ' ▼' }[h.column.getIsSorted() as string] ?? ''}
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((r) => (
            <tr key={r.id} className="border-b border-term-line/60 align-top hover:bg-term-panel2">
              {r.getVisibleCells().map((c) => (
                <td key={c.id} className="px-2 py-1">{flexRender(c.column.columnDef.cell, c.getContext())}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
