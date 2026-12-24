import type { Table } from "@tanstack/react-table";
import { Select } from "../atoms";

export function TableSort<T>({ table }: Readonly<{ table: Table<T> }>) {
  const { sorting } = table.getState();
  const sortable = table
    .getAllLeafColumns()
    .filter((column) => column.getCanSort());
  if (!sortable.length) return null;

  return (
    <Select
      className="mobile-sort"
      aria-label="Sort results"
      value={sorting.length ? JSON.stringify(sorting[0]) : ""}
      onChange={(event) =>
        table.setSorting(
          event.target.value ? [JSON.parse(event.target.value)] : [],
        )
      }
    >
      <option value="">Original order</option>
      {sortable.flatMap(({ id }) =>
        [false, true].map((desc) => (
          <option key={id + desc} value={JSON.stringify({ id, desc })}>
            {id} · {desc ? "Descending" : "Ascending"}
          </option>
        )),
      )}
    </Select>
  );
}
