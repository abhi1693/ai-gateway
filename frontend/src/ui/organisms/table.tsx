"use client";
import { Button, Link, Select, IconButton } from "@/ui/atoms";

import { useEffect, useState, type ReactNode } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Plus,
} from "lucide-react";
import {
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { SearchField } from "../molecules/fields";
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
}: {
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
  /** Cursor-paginated results are searched and ordered on the server. */
  pager?: ReactNode;
  empty: string;
}) {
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
    onGlobalFilterChange: setSearch,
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
  return (
    <section aria-label={label} className="data-table">
      {summary?.(
        total,
        search
          ? () => {
              setSearch("");
              table.setPageIndex(0);
            }
          : undefined,
      )}
      {pager !== undefined ? (
        tools
      ) : compact && rows.length <= 10 && !search ? (
        tools
      ) : (
        <div className="list-tools">
          <SearchField
            label={"Search " + label}
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              table.setPageIndex(0);
            }}
          />
          {tools}
          <Select
            className="mobile-sort"
            aria-label="Sort results"
            value={sorting.length ? JSON.stringify(sorting[0]) : ""}
            onChange={(e) =>
              table.setSorting(
                e.target.value ? [JSON.parse(e.target.value)] : [],
              )
            }
          >
            <option value="">Original order</option>
            {columns
              .filter((c) => c.value)
              .flatMap((c) =>
                [false, true].map((desc) => (
                  <option
                    key={c.label + desc}
                    value={JSON.stringify({ id: c.label, desc })}
                  >
                    {c.label} · {desc ? "Descending" : "Ascending"}
                  </option>
                )),
              )}
          </Select>
          {add && href && (
            <Link className="button primary add-record" href={href + "/add"}>
              <Plus />
              {add}
            </Link>
          )}
        </div>
      )}
      <div className="grid-frame">
        <div className="grid-scroll">
          <table aria-label={label}>
            <thead>
              {table.getHeaderGroups().map((group) => (
                <tr key={group.id}>
                  {group.headers.map((h) => {
                    const direction = h.column.getIsSorted();
                    return (
                      <th
                        key={h.id}
                        data-row-action={columns[h.index].rowAction}
                        scope="col"
                        aria-sort={
                          direction === "asc"
                            ? "ascending"
                            : direction === "desc"
                              ? "descending"
                              : undefined
                        }
                      >
                        {h.column.getCanSort() ? (
                          <Button onClick={h.column.getToggleSortingHandler()}>
                            {h.id}
                            {direction === "asc" ? (
                              <ArrowUp />
                            ) : direction === "desc" ? (
                              <ArrowDown />
                            ) : (
                              <ArrowUpDown />
                            )}
                          </Button>
                        ) : (
                          h.id
                        )}
                      </th>
                    );
                  })}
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
          </table>
        </div>
        {!total && (
          <p className="empty">{search ? "No matching results." : empty}</p>
        )}
        {pager ??
          (compact && rows.length <= 10 && !search ? null : (
            <Pager
              pageIndex={pageIndex}
              pageSize={pageSize}
              total={total}
              setPage={table.setPageIndex}
              setPageSize={table.setPageSize}
            />
          ))}
      </div>
    </section>
  );
}

export function Pager({
  pageIndex,
  pageSize,
  total,
  setPage,
  setPageSize,
}: {
  pageIndex: number;
  pageSize: number;
  total: number;
  setPage: (value: number) => void;
  setPageSize: (value: number) => void;
}) {
  return (
    <div className="pager">
      <span>
        {total
          ? pageIndex * pageSize +
            1 +
            "–" +
            Math.min((pageIndex + 1) * pageSize, total) +
            " of " +
            total
          : "0 results"}
      </span>
      <Select
        aria-label="Rows per page"
        value={pageSize}
        onChange={(e) => setPageSize(Number(e.target.value))}
      >
        {[10, 25, 50, 100].map((n) => (
          <option key={n} value={n}>
            {n} per page
          </option>
        ))}
      </Select>
      <IconButton
        label="Previous page"
        icon={ChevronLeft}
        onClick={() => setPage(pageIndex - 1)}
        disabled={pageIndex === 0}
      />
      <IconButton
        label="Next page"
        icon={ChevronRight}
        onClick={() => setPage(pageIndex + 1)}
        disabled={(pageIndex + 1) * pageSize >= total}
      />
    </div>
  );
}
