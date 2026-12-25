"use client";

import { Select, IconButton } from "@/ui/molecules";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { PagerLayout } from "../molecules/pager-layout";

type PagerProps = {
  pageIndex: number;
  setPage: (value: number) => void;
} & (
  | { pageSize: number; total: number; setPageSize: (value: number) => void }
  | { hasNext: boolean }
);

export function Pager(props: PagerProps) {
  const { pageIndex, setPage } = props;
  const counted = "total" in props;
  const first = counted ? pageIndex * props.pageSize : 0;
  const last = counted ? Math.min(first + props.pageSize, props.total) : 0;
  const hasNext = counted ? last < props.total : props.hasNext;
  function pageSummary() {
    if (counted)
      return props.total
        ? `${first + 1}–${last} of ${props.total}`
        : "0 results";
    return `Page ${pageIndex + 1}`;
  }
  return (
    <PagerLayout summary={pageSummary()}>
      {counted && (
        <Select
          aria-label="Rows per page"
          value={props.pageSize}
          onChange={(e) => props.setPageSize(Number(e.target.value))}
        >
          {[10, 25, 50, 100].map((n) => (
            <option key={n} value={n}>
              {n} per page
            </option>
          ))}
        </Select>
      )}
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
        disabled={!hasNext}
      />
    </PagerLayout>
  );
}
