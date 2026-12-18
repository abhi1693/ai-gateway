"use client";
import { useId, useRef, useState, type ReactNode } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Pencil,
  Plus,
  Search,
  Trash2,
  X,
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
export type View = "list" | "add" | "detail" | "edit";
export function recordId() {
  return window.location.pathname.split("/")[2];
}
export function Missing({ href }: { href: string }) {
  return (
    <div className="panel">
      <h2>Record unavailable</h2>
      <p>This record may have been removed or renamed.</p>
      <a href={href}>Back to list</a>
    </div>
  );
}
export function Confirm({
  label,
  title,
  children,
  action,
  busy,
  icon = <Trash2 />,
  compact = false,
  danger = true,
}: {
  label: string;
  title: string;
  children: ReactNode;
  action: () => void;
  busy: boolean;
  icon?: ReactNode;
  compact?: boolean;
  danger?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const id = useId();
  return (
    <>
      <button
        type="button"
        className={(danger ? "danger " : "") + (compact ? "square" : "")}
        disabled={busy}
        aria-label={title}
        title={title}
        onClick={() => dialog.current?.showModal()}
      >
        {icon}
        {!compact && label}
      </button>
      <dialog ref={dialog} aria-labelledby={id} aria-describedby={id + "-desc"}>
        <div className="dialog-heading">
          <h2 id={id}>{title}</h2>
          <button
            className="square"
            type="button"
            aria-label="Close"
            onClick={() => dialog.current?.close()}
          >
            <X />
          </button>
        </div>
        <p id={id + "-desc"}>{children}</p>
        <div className="actions">
          <button type="button" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
          <button
            type="button"
            className={danger ? "destructive" : "primary"}
            disabled={busy}
            onClick={() => {
              dialog.current?.close();
              action();
            }}
          >
            {label}
          </button>
        </div>
      </dialog>
    </>
  );
}
export function Edit({
  href,
  name,
  compact = false,
}: {
  href: string;
  name: string;
  compact?: boolean;
}) {
  return (
    <a
      href={href + "/edit"}
      className={compact ? "button square" : "button"}
      aria-label={"Edit " + name}
      title={"Edit " + name}
    >
      <Pencil />
      {!compact && "Edit"}
    </a>
  );
}
export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="facts">
      {items.map(([label, v]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}
export type Column<T> = {
  label: string;
  value?: (row: T) => string | number;
  render?: (row: T) => ReactNode;
};
export function Table<T>({
  label,
  rows,
  columns,
  href,
  add,
  tools,
  empty,
}: {
  label: string;
  rows: T[];
  columns: Column<T>[];
  href: string;
  add: string;
  tools?: ReactNode;
  empty: string;
}) {
  const [search, setSearch] = useState("");
  const [sorting, setSorting] = useState<SortingState>([]);
  const definitions: ColumnDef<T>[] = columns.map((c) => ({
    id: c.label,
    header: c.label,
    accessorFn: c.value,
    enableGlobalFilter: !!c.value,
    enableSorting: !!c.value,
  }));
  const table = useReactTable({
    data: rows,
    columns: definitions,
    state: { globalFilter: search, sorting },
    onGlobalFilterChange: setSearch,
    onSortingChange: setSorting,
    globalFilterFn: "includesString",
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });
  const { pageIndex, pageSize } = table.getState().pagination;
  const total = table.getFilteredRowModel().rows.length;
  return (
    <section aria-label={label}>
      <div className="list-tools">
        <label className="lookup">
          <Search />
          <input
            type="search"
            aria-label={"Search " + label}
            placeholder={"Search " + label}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        {tools}
        <a className="button primary add-record" href={href + "/add"}>
          <Plus />
          {add}
        </a>
      </div>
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
                          <button onClick={h.column.getToggleSortingHandler()}>
                            {h.id}
                            {direction === "asc" ? (
                              <ArrowUp />
                            ) : direction === "desc" ? (
                              <ArrowDown />
                            ) : (
                              <ArrowUpDown />
                            )}
                          </button>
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
                    <td key={c.id}>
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
          <select
            aria-label="Rows per page"
            value={pageSize}
            onChange={(e) => table.setPageSize(Number(e.target.value))}
          >
            {[10, 25, 50, 100].map((n) => (
              <option key={n} value={n}>
                {n} per page
              </option>
            ))}
          </select>
          <button
            className="square"
            aria-label="Previous page"
            onClick={() => table.previousPage()}
            disabled={!table.getCanPreviousPage()}
          >
            <ChevronLeft />
          </button>
          <button
            className="square"
            aria-label="Next page"
            onClick={() => table.nextPage()}
            disabled={!table.getCanNextPage()}
          >
            <ChevronRight />
          </button>
        </div>
      </div>
    </section>
  );
}
