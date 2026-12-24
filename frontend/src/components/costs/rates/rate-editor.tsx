"use client";

import { useRef, useState } from "react";
import { Plus } from "lucide-react";
import type { Price } from "@/lib/api/generated";
import { Button, Icon } from "@/ui/atoms";
import { RateRow } from "./rate-row";

export function RateEditor({ initial }: Readonly<{ initial: Price[] }>) {
  const [rows, setRows] = useState(() => initial.map((_, index) => index));
  const next = useRef(rows.length);
  return (
    <div className="wide">
      <div className="cost-heading">
        <h3>Private rates</h3>
        <Button
          type="button"
          disabled={rows.length >= 32}
          onClick={() => setRows([...rows, next.current++])}
        >
          <Icon icon={Plus} />
          Add rate
        </Button>
      </div>
      <small>
        Use the agreed net price and UTC dates. Leave conditions blank to match
        all calls. More specific matching rates take precedence. Avoid
        overlapping conditions. Saved changes apply to future calls. Rates for
        local models count toward internal allocation only.
      </small>
      {rows.map((id, index) => (
        <RateRow
          key={id}
          index={index}
          rate={initial[id]}
          remove={() => setRows(rows.filter((k) => k !== id))}
        />
      ))}
    </div>
  );
}
