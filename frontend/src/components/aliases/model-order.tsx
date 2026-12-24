"use client";

import { ArrowUp, X } from "lucide-react";
import { IconButton, Label, Select } from "@/ui/atoms";

export function ModelOrder({
  id,
  models,
  available,
  onChange,
}: Readonly<{
  id: string;
  models: string[];
  available: string[];
  onChange: (models: string[]) => void;
}>) {
  const choices = available.filter((m) => !models.includes(m));
  return (
    <>
      <Label>
        Add model in priority order
        <Select
          id={id}
          value=""
          disabled={!choices.length || models.length >= 32}
          onChange={(e) => onChange([...models, e.target.value])}
        >
          <option disabled value="">
            {models.length >= 32
              ? "32 models selected"
              : choices.length
                ? "Choose a model"
                : models.length
                  ? "All models added"
                  : "No models available"}
          </option>
          {choices.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </Select>
      </Label>
      {models.map((m, i) => (
        <div className="wide alias-line" key={m}>
          <span className="grow">
            {i + 1}. {m}
            {!available.includes(m) ? " · Unavailable" : ""}
          </span>
          <div className="alias-actions">
            <IconButton
              variant="quiet"
              label={"Move " + m + " up"}
              icon={ArrowUp}
              disabled={!i}
              onClick={() => {
                const next = [...models];
                [next[i - 1], next[i]] = [m, next[i - 1]];
                onChange(next);
              }}
            />
            <IconButton
              variant="quiet"
              label={"Remove " + m}
              id={id + "-remove-" + i}
              icon={X}
              onClick={() => onChange(models.filter((n) => n !== m))}
            />
          </div>
        </div>
      ))}
    </>
  );
}
