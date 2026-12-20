"use client";
import { useRef, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { type Price, PriceMedium } from "@/lib/api/generated";
import { Button, Icon, IconButton, Input, Label, Select } from "@/ui/atoms";
import { format, units } from "../registry/format";
import { usd } from "./shared";

type Medium = NonNullable<Price["medium"]>;
type Unit = NonNullable<Price["unit"]>;
type Direction = Price["direction"];
const token: Unit[] = ["token"];
const seconds: Unit[] = ["second", "minute", "hour"];
const fields: Record<Medium, Partial<Record<Direction, Unit[]>>> = {
  text: {
    input: token,
    output: token,
    cache_read: token,
    cache_write: token,
    request: ["request"],
  },
  image: {
    input: ["token", "image"],
    output: ["token", "image", "megapixel"],
    cache_read: token,
    request: ["request", "image"],
  },
  audio: { input: token, output: ["token", ...seconds], cache_read: token },
  video: {
    input: token,
    output: seconds,
    request: ["request"],
    cache_read: token,
  },
  reasoning: { output: token },
  web_search: { request: ["search"] },
  container: { request: ["request"] },
};
export const terms = (p: Price) =>
  [
    p.starts && "From " + p.starts,
    p.ends && "Before " + p.ends,
    p.min_context != null && "≥ " + p.min_context + " input tokens",
    p.max_context != null && "≤ " + p.max_context + " input tokens",
    p.tier && "Tier " + p.tier,
    p.resolution,
    p.quality,
  ]
    .filter(Boolean)
    .join(" · ");
export function Rates({ rates }: { rates: Price[] }) {
  if (!rates.length) return null;
  return (
    <dl className="cost-facts">
      {rates.map((p, i) => (
        <div key={i}>
          <dt>
            {format(p.medium ?? "text")} {p.direction.replace("_", " ")}
          </dt>
          <dd>
            {usd(p.usd)} / {units(p)}
            <small>{terms(p)}</small>
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Row({
  index,
  rate,
  remove,
}: {
  index: number;
  rate?: Price;
  remove: () => void;
}) {
  const [medium, change] = useState<Medium>(rate?.medium ?? "text");
  const [direction, set] = useState<Direction>(rate?.direction ?? "input");
  const choices = fields[medium];
  return (
    <fieldset className="cost-rate">
      <legend>Rate {index + 1}</legend>
      <Label>
        Usage
        <Select
          name="rate-medium"
          value={medium}
          onChange={(e) => {
            const medium = e.target.value as Medium;
            change(medium);
            set(Object.keys(fields[medium])[0] as Direction);
          }}
        >
          {Object.values(PriceMedium).map((k) => (
            <option key={k} value={k}>
              {format(k.replaceAll("_", " "))}
            </option>
          ))}
        </Select>
      </Label>
      <Label>
        Direction
        <Select
          name="rate-direction"
          value={direction}
          onChange={(e) => set(e.target.value as Direction)}
        >
          {Object.keys(choices).map((d) => (
            <option key={d} value={d}>
              {d.replace("_", " ")}
            </option>
          ))}
        </Select>
      </Label>
      <Label>
        Per
        <Select
          key={medium + direction}
          name="rate-unit"
          defaultValue={rate?.unit ?? "token"}
        >
          {choices[direction]?.map((unit) => (
            <option key={unit} value={unit}>
              {units({ unit, direction, usd: 0 })}
            </option>
          ))}
        </Select>
      </Label>
      <Label>
        USD
        <Input
          name="rate-usd"
          type="number"
          defaultValue={rate?.usd}
          min={0}
          max={1e9}
          step="any"
          required
        />
      </Label>
      <Label>
        Effective from
        <Input
          type="date"
          name="rate-starts"
          defaultValue={rate?.starts ?? ""}
        />
      </Label>
      <Label>
        Ends before
        <Input type="date" name="rate-ends" defaultValue={rate?.ends ?? ""} />
      </Label>
      <Label>
        Min input tokens
        <Input
          type="number"
          min={0}
          max={1e10}
          name="rate-min_context"
          defaultValue={rate?.min_context ?? ""}
        />
      </Label>
      <Label>
        Max input tokens
        <Input
          type="number"
          min={1}
          max={1e10}
          name="rate-max_context"
          defaultValue={rate?.max_context ?? ""}
        />
      </Label>
      {(["tier", "resolution", "quality"] as const).map((k) => (
        <Label key={k}>
          {k === "tier"
            ? "Service tier"
            : k === "quality"
              ? "Quality"
              : "Resolution"}
          <Input
            maxLength={64}
            name={"rate-" + k}
            defaultValue={rate?.[k] ?? ""}
            placeholder="Any"
          />
        </Label>
      ))}
      <IconButton
        variant="danger"
        label={"Remove rate " + (index + 1)}
        icon={Trash2}
        onClick={remove}
      />
    </fieldset>
  );
}
export function RateEditor({ initial }: { initial: Price[] }) {
  const [rows, set] = useState(() => initial.map((_, index) => index));
  const next = useRef(rows.length);
  return (
    <div className="wide">
      <div className="cost-heading">
        <h3>Private rates</h3>
        <Button
          type="button"
          disabled={rows.length >= 32}
          onClick={() => set([...rows, next.current++])}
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
        <Row
          key={id}
          index={index}
          rate={initial[id]}
          remove={() => set(rows.filter((k) => k !== id))}
        />
      ))}
    </div>
  );
}
export function readRates(f: FormData): Price[] {
  const values = (key: string, i: number) =>
    String(f.getAll("rate-" + key)[i] ?? "").trim();
  return f.getAll("rate-medium").map((_, i) => {
    const p: Price = {
      medium: values("medium", i) as Medium,
      direction: values("direction", i) as Direction,
      unit: values("unit", i) as Unit,
      usd: Number(values("usd", i)),
    };
    for (const k of [
      "starts",
      "ends",
      "tier",
      "resolution",
      "quality",
    ] as const)
      if (values(k, i)) p[k] = values(k, i);
    for (const k of ["min_context", "max_context"] as const)
      if (values(k, i)) p[k] = Number(values(k, i));
    return p;
  });
}
