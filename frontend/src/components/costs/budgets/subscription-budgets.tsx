"use client";

import { useState } from "react";
import { useQueries } from "@tanstack/react-query";
import { getConnections, href } from "@/components/providers/connections";
import { duration } from "@/components/quota";
import {
  getGetProviderUsageQueryOptions,
  setSubscriptionBudget,
  type UsageWindow,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { Button, Form, Input, Select } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import type { Scope } from "@/components/costs/shared";
import { Warning } from "@/components/costs/warning";
import { modes, resetDate } from "./policy";

export type Subscription = {
  name: string;
  title: string;
  url: string;
  caps: Record<string, number>;
  tracking: Record<string, number>;
};
export type WindowBudget = {
  subscription: Subscription;
  minutes: string;
  description: string;
  limit: number;
  mode: keyof typeof modes;
  used?: number;
  reset?: number;
};

export function subscriptionAccounts(ctx: Scope): Subscription[] {
  const data = ctx.data;
  if (!("quota_caps" in data)) return [];
  return getConnections(data)
    .filter((c) => Object.hasOwn(data.quota_caps, c.name))
    .map((c) => {
      const name = c.name;
      const tracking = data.quota_tracking[name] ?? {};
      return {
        name,
        title: c.brand + " · " + name,
        url: href(c),
        tracking,
        caps: { ...tracking, ...data.quota_caps[name] },
      };
    });
}

export function useSubscriptions(ctx: Scope, selected?: string) {
  const subscriptions = subscriptionAccounts(ctx);
  const active = subscriptions.filter((s) =>
    selected ? s.name === selected : Object.keys(s.caps).length,
  );
  const queries = useQueries({
    queries: active.map((s) =>
      getGetProviderUsageQueryOptions(s.name, { query: poll(60000) }),
    ),
  });
  const reports = new Map(active.map((s, i) => [s.name, queries[i]]));
  const rows = active.flatMap((subscription) => {
    const quota = reports.get(subscription.name)?.data?.quota;
    const plan = quota?.plan
      ?.trim()
      .replaceAll("_", " ")
      .replace(/\b\w/g, (c) => c.toUpperCase());
    const description = ["ChatGPT", plan, "subscription"]
      .filter(Boolean)
      .join(" ");
    return Object.entries(subscription.caps).map(([minutes, limit]) => ({
      subscription,
      minutes,
      mode: (minutes in subscription.tracking
        ? "track"
        : "enforce") as keyof typeof modes,
      limit,
      description,
      ...usage(quota?.windows, minutes),
    }));
  });
  return { subscriptions, rows, reports };
}

function usage(windows: UsageWindow[] | undefined, minutes: string) {
  const matches = windows?.filter((w) => String(w.minutes) === minutes);
  if (
    !matches?.length ||
    matches.some(
      (w) =>
        w.used_percent == null ||
        (w.resets_at != null && w.resets_at <= Date.now() / 1000),
    )
  )
    return {};
  const highest = matches.reduce(
    (a, b) => (Number(a.used_percent) >= Number(b.used_percent) ? a : b),
    matches[0],
  );
  return {
    used: highest.used_percent ?? undefined,
    reset: highest.resets_at ?? undefined,
  };
}

export function changeWindow(
  ctx: Scope,
  row: WindowBudget,
  change?: { mode: WindowBudget["mode"]; limit: number },
) {
  const { name, caps, tracking } = row.subscription;
  const enforced = { ...caps };
  const tracked = { ...tracking };
  for (const key of Object.keys(tracking)) delete enforced[key];
  delete enforced[row.minutes];
  delete tracked[row.minutes];
  if (change) {
    const limits = change.mode === "track" ? tracked : enforced;
    limits[row.minutes] = change.limit;
  }
  return saveLimits(
    ctx,
    name,
    enforced,
    tracked,
    change ? "Budget updated." : "Budget deleted.",
  );
}

function saveLimits(
  ctx: Scope,
  name: string,
  quota_caps: Record<string, number>,
  quota_tracking: Record<string, number>,
  confirmation: string,
) {
  if (!("owner" in ctx.data)) throw new Error("Select a workspace.");
  const revision = ctx.data.revision;
  return ctx.run(
    () =>
      setSubscriptionBudget(
        name,
        { revision, quota_caps, quota_tracking },
        ctx.options,
      ),
    confirmation,
  );
}

export function SubscriptionForm({
  ctx,
  subscription,
  select,
  close,
  scope,
}: {
  ctx: Scope;
  subscription: Subscription;
  select: (name: string) => void;
  close: () => void;
  scope: React.ReactNode;
}) {
  const { subscriptions, reports } = useSubscriptions(ctx, subscription.name);
  const [error, setError] = useState<string>();
  const { name, caps } = subscription;
  const report = reports.get(name);
  const windows = report?.data?.quota?.windows;
  const periods = new Set(Object.keys(caps));
  for (const w of windows ?? [])
    if (w.minutes && w.used_percent != null) periods.add(String(w.minutes));
  return (
    <Form
      key={name}
      onSubmit={async (values) => {
        const limits: Record<string, number> = {};
        const tracking: Record<string, number> = {};
        for (const key of periods) {
          const value = values.get(key);
          if (value) {
            const target =
              values.get("policy-" + key) === "enforce" ? limits : tracking;
            target[key] = Number(value);
          }
        }
        const next = { ...tracking, ...limits };
        if (!Object.keys(caps).length && !Object.keys(next).length) {
          setError("Enter at least one limit.");
          return;
        }
        const changes = new Set<string>();
        for (const key of periods) {
          if (!(key in next)) {
            if (key in caps) changes.add("deleted");
          } else if (!(key in caps)) changes.add("created");
          else if (
            next[key] !== caps[key] ||
            Object.hasOwn(tracking, key) !==
              Object.hasOwn(subscription.tracking, key)
          )
            changes.add("updated");
        }
        if (!changes.size) {
          close();
          return;
        }
        const message = await saveLimits(
          ctx,
          name,
          limits,
          tracking,
          changes.size === 1
            ? "Budget " + [...changes][0] + "."
            : "Budget changes saved.",
        );
        if (message) setError(message);
        else close();
      }}
    >
      {scope}
      <Field label="Provider account">
        {(props) => (
          <Select
            {...props}
            value={name}

            onChange={(e) => {
              select(e.target.value);
              setError(undefined);
            }}
          >
            {subscriptions.map((s) => (
              <option key={s.name} value={s.name}>
                {s.title}
              </option>
            ))}
          </Select>
        )}
      </Field>
      {periods.size ? (
        <>
          <div className="subscription-periods">
            {[...periods]
              .sort((a, b) => +a - +b)
              .map((key) => {
                const { used, reset } = usage(windows, key);
                return (
                  <div className="cost-pair" key={key}>
                    <Field
                      label={duration(+key) + " limit (%)"}
                      hint={
                        used == null
                          ? "Usage unavailable"
                          : used +
                            "% used" +
                            (reset ? " · Resets " + resetDate(reset) : "")
                      }
                    >
                      {(props) => (
                        <Input
                          {...props}
                          type="number"
                          name={key}
                          min={1}
                          max={100}
                          step={1}
                          placeholder="No limit"
                          defaultValue={caps[key]}
                        />
                      )}
                    </Field>
                    <Field label="Policy">
                      {(props) => (
                        <Select
                          {...props}
                          aria-label={duration(+key) + " policy"}
                          name={"policy-" + key}
                          defaultValue={
                            key in caps && !(key in subscription.tracking)
                              ? "enforce"
                              : "track"
                          }
                        >
                          {Object.entries(modes).map(([value, label]) => (
                            <option key={value} value={value}>
                              {label}
                            </option>
                          ))}
                        </Select>
                      )}
                    </Field>
                  </div>
                );
              })}
          </div>
          <small>
            Track only shows usage. Enforce stops direct calls and lets aliases
            switch accounts at the limit. Leave a field blank for no limit.
          </small>
        </>
      ) : (
        <p role="status">
          {report?.isPending
            ? "Loading usage…"
            : "No usage windows available for this account."}
        </p>
      )}
      {error && <Warning error={new Error(error)} />}
      <div className="actions">
        <Button onClick={close} disabled={ctx.busy}>
          Cancel
        </Button>
        <Button
          type="submit"
          variant="primary"
          disabled={ctx.busy || !periods.size}
        >
          {ctx.busy
            ? "Saving…"
            : Object.keys(caps).length
              ? "Save changes"
              : "Create budget"}
        </Button>
      </div>
    </Form>
  );
}
