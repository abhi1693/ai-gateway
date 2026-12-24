"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Plus } from "lucide-react";
import {
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { TableFrame } from "../molecules/table-frame";
import { TableHeader } from "../molecules/table-header";
import { TableSort } from "../molecules/table-sort";
import { TableTools } from "../molecules/table-tools";
import { Pager } from "./pager";

export type Column<T> = {
  label: string;
  /** Keep a compact row action beside the title when columns stack. */
  rowAction?: boolean;
  value?: (row: T) => string | number;
  render?: (row: T) => ReactNode;
};

export function Table<T>({
  label,
  rows,
  rowId,
  columns,
  href,
  add,
  tools,
  summary,
  compact = false,
  pager,
  empty,
}: Readonly<{
  label: string;
  rows: T[];
  rowId?: (row: T) => string;
  columns: Column<T>[];
  href?: string;
  add?: string;
  tools?: ReactNode;
  summary?: (total: number, clearSearch?: () => void) => ReactNode;
  /** Omit search and pagination when the whole collection fits on one page. */
  compact?: boolean;
  /** Provide server pagination or pass null to keep all rows in source order. */
  pager?: ReactNode;
  empty: string;
}>) {
  const [search, setSearch] = useState("");
  const [sorting, setSorting] = useState<SortingState>([]);
  const definitions: ColumnDef<T>[] = columns.map((c) => ({
    id: c.label,
    header: c.label,
    accessorFn: c.value,
    enableGlobalFilter: !!c.value,
    enableSorting: pager === undefined && !!c.value,
  }));
  const table = useReactTable({
    data: rows,
    getRowId: rowId,
    columns: definitions,
    state: { globalFilter: search, sorting },
    onGlobalFilterChange: (change) => {
      setSearch(change);
      table.setPageIndex(0);
    },
    onSortingChange: (change) => {
      setSorting(change);
      table.setPageIndex(0);
    },
    // Background polling can replace the rows while the user is reading.
    autoResetPageIndex: false,
    globalFilterFn: "includesString",
    manualPagination: pager !== undefined,
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });
  const { pageIndex, pageSize } = table.getState().pagination;
  const total = table.getFilteredRowModel().rows.length;
  useEffect(() => {
    const last = Math.max(0, Math.ceil(total / pageSize) - 1);
    if (pager === undefined && pageIndex > last) table.setPageIndex(last);
  }, [pager, pageIndex, pageSize, total, table]);
  const showControls =
    pager === undefined && (!compact || rows.length > 10 || !!search);
  return (
    <section aria-label={label} className="data-table">
      {summary?.(total, search ? () => table.setGlobalFilter("") : undefined)}
      {showControls ? (
        <TableTools
          search={{
            label: "Search " + label,
            value: search,
            onChange: (event) => table.setGlobalFilter(event.target.value),
          }}
          action={
            add && href
              ? { label: add, icon: Plus, href: href + "/add" }
              : undefined
          }
        >
          {tools}
          <TableSort table={table} />
        </TableTools>
      ) : (
        tools
      )}
      <TableFrame
        label={label}
        footer={
          <>
            {!total && (
              <p className="empty">{search ? "No matching results." : empty}</p>
            )}
            {showControls ? (
              <Pager
                pageIndex={pageIndex}
                pageSize={pageSize}
                total={total}
                setPage={table.setPageIndex}
                setPageSize={table.setPageSize}
              />
            ) : (
              pager
            )}
          </>
        }
      >
        <thead>
          {table.getHeaderGroups().map((group) => (
            <tr key={group.id}>
              {group.headers.map((header) => (
                <TableHeader
                  key={header.id}
                  header={header}
                  rowAction={columns[header.index].rowAction}
                />
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((r) => (
            <tr key={r.id}>
              {r.getVisibleCells().map((c, i) => (
                <td
                  key={c.id}
                  data-label={columns[i].label}
                  data-row-action={columns[i].rowAction}
                >
                  {columns[i].render?.(r.original) ??
                    String(c.getValue() ?? "")}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </TableFrame>
    </section>
  );
}
