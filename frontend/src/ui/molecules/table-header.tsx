import type { Header, RowData } from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { Button, Icon } from "../atoms";
import type { TableFeatures } from "./table-features";

export function TableHeader<T extends RowData>({
  header,
  rowAction,
}: Readonly<{
  header: Header<TableFeatures, T>;
  rowAction?: boolean;
}>) {
  const { column } = header;
  const direction = column.getIsSorted();
  function sortIcon() {
    if (direction === "asc") return ArrowUp;
    return direction === "desc" ? ArrowDown : ArrowUpDown;
  }
  function sortDirection() {
    if (direction === "asc") return "ascending";
    return direction === "desc" ? "descending" : undefined;
  }
  return (
    <th data-row-action={rowAction} scope="col" aria-sort={sortDirection()}>
      {column.getCanSort() ? (
        <Button type="button" onClick={column.getToggleSortingHandler()}>
          {header.id}
          <Icon icon={sortIcon()} />
        </Button>
      ) : (
        header.id
      )}
    </th>
  );
}
