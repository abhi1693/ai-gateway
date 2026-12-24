import type { Header } from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { Button, Icon } from "../atoms";

export function TableHeader<T>({
  header,
  rowAction,
}: Readonly<{
  header: Header<T, unknown>;
  rowAction?: boolean;
}>) {
  const { column } = header;
  const direction = column.getIsSorted();
  return (
    <th
      data-row-action={rowAction}
      scope="col"
      aria-sort={
        direction === "asc"
          ? "ascending"
          : direction === "desc"
            ? "descending"
            : undefined
      }
    >
      {column.getCanSort() ? (
        <Button type="button" onClick={column.getToggleSortingHandler()}>
          {header.id}
          <Icon
            icon={
              direction === "asc"
                ? ArrowUp
                : direction === "desc"
                  ? ArrowDown
                  : ArrowUpDown
            }
          />
        </Button>
      ) : (
        header.id
      )}
    </th>
  );
}
