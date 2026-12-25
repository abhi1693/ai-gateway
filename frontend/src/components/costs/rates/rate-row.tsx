"use client";

import { useState } from "react";
import { Trash2 } from "lucide-react";
import { type Price, PriceMedium } from "@/lib/api/generated";
import { Fieldset, Input, Label } from "@/ui/atoms";
import { IconButton, Select } from "@/ui/molecules";
import { format, units } from "@/components/registry/format";
import type { Medium, Unit, Direction } from "./pricing";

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

export function RateRow({
  index,
  rate,
  remove,
}: Readonly<{
  index: number;
  rate?: Price;
  remove: () => void;
}>) {
  const [medium, setMedium] = useState<Medium>(rate?.medium ?? "text");
  const [direction, setDirection] = useState<Direction>(
    rate?.direction ?? "input",
  );
  const choices = fields[medium];
  return (
    <Fieldset className="cost-rate" legend={<>Rate {index + 1}</>}>
      <Label>
        Usage
        <Select
          name="rate-medium"
          value={medium}
          onChange={(e) => {
            const medium = e.target.value as Medium;
            setMedium(medium);
            setDirection(Object.keys(fields[medium])[0] as Direction);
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
          onChange={(e) => setDirection(e.target.value as Direction)}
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
      {(["tier", "resolution", "quality"] as const).map((k) => {
        function fieldLabel() {
          if (k === "tier") return "Service tier";
          return k === "quality" ? "Quality" : "Resolution";
        }
        return (
          <Label key={k}>
            {fieldLabel()}
            <Input
              maxLength={64}
              name={"rate-" + k}
              defaultValue={rate?.[k] ?? ""}
              placeholder="Any"
            />
          </Label>
        );
      })}
      <IconButton
        variant="danger"
        label={"Remove rate " + (index + 1)}
        icon={Trash2}
        onClick={remove}
      />
    </Fieldset>
  );
}
