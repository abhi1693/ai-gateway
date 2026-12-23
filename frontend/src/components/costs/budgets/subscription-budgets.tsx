"use client";

import { useState } from "react";
import { Gauge } from "lucide-react";
import type { Context } from "@/components/workspace/context";
import { duration } from "@/components/quota";
import {
  setSubscriptionBudget,
  useGetProviderUsage,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { Button, Form, Input, Select } from "@/ui/atoms";
import { date } from "@/ui/date";
import { Field } from "@/ui/molecules/fields";
import { DetailSection } from "@/ui/templates/detail";

export function SubscriptionBudgets({ ctx }: { ctx: Context }) {
  const [selected, select] = useState("");
  const names = Object.keys(ctx.data.quota_caps);
  const name = names.includes(selected) ? selected : names[0];
  if (!name) return null;
  return (
    <DetailSection title="Subscription budgets" icon={Gauge}>
      <p>
        All models on a connection share its limits. If a configured limit is
        reached or usage cannot be verified, aliases skip this connection and
        direct requests return HTTP 429.
      </p>
      {names.length > 1 ? (
        <Field label="Subscription">
          {(props) => (
            <Select
              {...props}
              value={name}
              onChange={(e) => select(e.target.value)}
            >
              {names.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </Select>
          )}
        </Field>
      ) : (
        <strong>{name}</strong>
      )}
      <WindowForm key={name} ctx={ctx} name={name} />
    </DetailSection>
  );
}

function WindowForm({ ctx, name }: { ctx: Context; name: string }) {
  const { data, isPending } = useGetProviderUsage(name, {
    query: poll(60_000),
  });
  const saved = ctx.data.quota_caps[name];
  const windows = data?.quota?.windows ?? [];
  const periods = new Set(Object.keys(saved));
  for (const w of windows)
    if (w.minutes && w.used_percent != null) periods.add(String(w.minutes));
  if (!periods.size)
    return (
      <p role="status">
        {isPending
          ? "Loading usage…"
          : "No usage windows reported for this subscription."}
      </p>
    );
  return (
    <Form
      className="workspace-form"
      key={JSON.stringify(saved)}
      onSubmit={(values) => {
        const quota_caps: Record<string, number> = {};
        for (const key of periods) {
          const value = values.get(key);
          if (value) quota_caps[key] = Number(value);
        }
        void ctx.run(
          () =>
            setSubscriptionBudget(
              name,
              { revision: ctx.data.revision, quota_caps },
              ctx.options,
            ),
          "Subscription budget saved",
        );
      }}
    >
      <p>
        Choose when to stop as a percentage of each window. Leave a field blank
        to remove its limit. Allow headroom for delayed reports and requests
        already in progress.
      </p>
      <div className="cost-pair">
        {[...periods]
          .sort((a, b) => Number(a) - Number(b))
          .map((key) => {
            const matches = windows.filter((w) => String(w.minutes) === key);
            const hint = matches
              .map((w) =>
                [
                  matches.length > 1 ? w.label : "",
                  w.used_percent == null
                    ? "Usage unavailable"
                    : w.used_percent + "% used",
                  w.resets_at ? "Resets " + date(w.resets_at) : "",
                ]
                  .filter(Boolean)
                  .join(" · "),
              )
              .join(" / ");
            return (
              <Field
                key={key}
                label={duration(Number(key)) + " limit (% used)"}
                hint={hint || "Usage unavailable"}
              >
                {(props) => (
                  <Input
                    {...props}
                    type="number"
                    min={1}
                    max={100}
                    step={1}
                    name={key}
                    defaultValue={saved[key]}
                    placeholder="No limit"
                  />
                )}
              </Field>
            );
          })}
      </div>
      <div className="actions">
        <Button type="submit" variant="primary" disabled={ctx.busy}>
          Save subscription budget
        </Button>
      </div>
    </Form>
  );
}
