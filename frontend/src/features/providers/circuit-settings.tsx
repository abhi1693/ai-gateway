"use client";

import { useState } from "react";
import { Activity } from "lucide-react";
import { Label, Input } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { DetailSection } from "@/ui/organisms/detail";
import type { CircuitBreaker } from "@/lib/api/generated";

const fields = [
  ["failure_threshold", "Failures before cooldown", 3, 1, 100],
  ["cooldown_seconds", "Initial cooldown (seconds)", 30, 1, 3600],
  ["max_cooldown_seconds", "Maximum cooldown (seconds)", 300, 1, 86400],
  ["recovery_probes", "Concurrent recovery probes", 1, 1, 10],
  ["slow_call_ms", "Slow call threshold (ms)", null, 100, 3600000],
] as const;

export function readCircuit(form: FormData): CircuitBreaker | undefined {
  const mode = form.get("breaker");
  if (!mode) return;
  if (mode === "off") return { enabled: false };
  if (mode === "default") return {};
  return {
    scope: form.get("breaker_scope") === "connection" ? "connection" : "model",
    ...Object.fromEntries(
      fields.map(([key]) => [
        key,
        form.get(key) ? Number(form.get(key)) : null,
      ]),
    ),
  };
}

export function CircuitSettings({
  current,
  disabled,
}: Readonly<{
  current?: CircuitBreaker | null;
  disabled: boolean;
}>) {
  const custom =
    current?.scope === "connection" ||
    fields.some(([key, , initial]) => (current?.[key] ?? initial) !== initial);
  function circuitMode() {
    if (current?.enabled === false) return "off";
    return custom ? "custom" : "default";
  }
  const [mode, setMode] = useState(circuitMode());
  const [minimum, setMinimum] = useState(current?.cooldown_seconds ?? 30);
  return (
    <DetailSection title="Circuit breaker" icon={Activity}>
      <div className="provider-fields">
        <Label>
          Recovery policy
          <Select
            name="breaker"
            disabled={disabled}
            value={mode}
            onChange={(e) => setMode(e.target.value)}
          >
            <option value="default">Automatic</option>
            <option value="custom">Custom</option>
            <option value="off">Off</option>
          </Select>
        </Label>
        {mode === "default" && (
          <p className="detail-note">
            After 3 failures, pause the affected model for 30 seconds. Repeated
            failures extend the pause up to 5 minutes.
          </p>
        )}
        {mode === "custom" && (
          <>
            <Label>
              Pause requests to
              <Select
                name="breaker_scope"
                disabled={disabled}
                defaultValue={current?.scope ?? "model"}
              >
                <option value="model">Affected model only</option>
                <option value="connection">Entire connection</option>
              </Select>
            </Label>
            {fields.map(([key, title, initial, min, max]) => (
              <Label key={key}>
                {title}
                <Input
                  name={key}
                  type="number"
                  min={key === "max_cooldown_seconds" ? minimum : min}
                  max={max}
                  required={initial != null}
                  disabled={disabled}
                  placeholder={initial == null ? "Off" : undefined}
                  defaultValue={current?.[key] ?? initial ?? ""}
                  onChange={
                    key === "cooldown_seconds"
                      ? (e) => setMinimum(Number(e.target.value))
                      : undefined
                  }
                />
              </Label>
            ))}
          </>
        )}
      </div>
    </DetailSection>
  );
}
