"use client";

import { ArrowUp, X } from "lucide-react";
import { Label } from "@/ui/atoms";
import { IconButton, Select } from "@/ui/molecules";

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
  function modelPlaceholder() {
    if (models.length >= 32) return "32 models selected";
    if (choices.length) return "Choose a model";
    return models.length ? "All models added" : "No models available";
  }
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
            {modelPlaceholder()}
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
