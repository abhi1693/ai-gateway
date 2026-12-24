"use client";

import { Segments } from "@/ui/molecules/segments";
import { useState } from "react";
import { X } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import { GetAccountCostsPeriod } from "@/lib/api/generated";
import { Updated } from "@/components/monitoring/updated";
import { Statements } from "@/components/costs/statements";
import { Calls } from "@/components/costs/calls";
import {
  calendar,
  dimensions,
  fieldFor,
  params,
  useControls,
  useCosts,
  type Group,
  type Scope,
  type Section,
  type Filters,
} from "@/components/costs/shared";
import { Warning } from "@/components/costs/warning";
import { windows, type Update } from "./filters";
import { Toolbar } from "./toolbar";
import { Headline } from "./headline";
import { Breakdown } from "./breakdown";

const accountSections = { summary: "Breakdown", calls: "Provider calls" };
const sections = {
  ...accountSections,
  statements: "Reconcile",
};

const fieldNames = Object.fromEntries(
  Object.entries(dimensions).map(([k, v]) => [fieldFor(k as Group), v]),
);

const exact = {
  trace_id: "Trace",
  job_id: "Job",
  chat_id: "Conversation",
  turn_id: "Turn",
};

function initial(scoped: boolean) {
  const q = new URLSearchParams(location.search);
  const raw = q.get("section") ?? "";
  const section =
    Object.hasOwn(sections, raw) && (scoped || raw !== "statements")
      ? (raw as Section)
      : "summary";
  const group = q.get("group") as Group;
  const period = q.get("period") as GetAccountCostsPeriod;
  function selectedGroup() {
    if (
      group &&
      Object.hasOwn(dimensions, group) &&
      (group !== "workspace" || !scoped)
    )
      return group;
    return scoped ? "provider" : "workspace";
  }
  const f: Filters = {
    group: selectedGroup(),
    period: "month",
  };
  if (Object.hasOwn(windows, period)) {
    if (period === "custom") {
      const start = Number(q.get("start")),
        end = Number(q.get("end"));
      if (
        Number.isInteger(start) &&
        start >= 0 &&
        end > start &&
        end <= 1e11 &&
        Number.isInteger(end)
      )
        Object.assign(f, { period, start, end });
    } else f.period = period;
  }
  for (const key of [...Object.keys(fieldNames), ...Object.keys(exact)]) {
    const value = q.get(key);
    if (!value || value.length > 256 || (scoped && key === "workspace_id"))
      continue;
    if (key === "traffic" && !["all", "live", "evaluation"].includes(value))
      continue;
    if (
      ["workspace_id", "trace_id", "job_id"].includes(key) &&
      !/^[a-f0-9]{32}$/.test(value)
    )
      continue;
    Object.assign(f, { [key]: value });
  }
  return { f, section };
}

export function CostView({
  ctx,
  onFilter,
}: Readonly<{
  ctx: Scope;
  onFilter: (value?: string | null) => void;
}>) {
  const scoped = "owner" in ctx.data;
  const [{ f, section }, set] = useState(() => initial(scoped));
  const reporting = section === "summary" || section === "calls";
  const query = useCosts(scoped, f, reporting);
  const controls = useControls(scoped);
  const update: Update = (patch, next = section) => {
    const filters = { ...f, ...patch };
    set({ f: filters, section: next });
    onFilter(filters.workspace_id);
    history.replaceState(null, "", location.pathname + params(filters, next));
  };
  const data = query.data;
  return (
    <div className="cost-view">
      <div className="cost-menu">
        <Segments<Section>
          label="Cost sections"
          options={scoped ? sections : accountSections}
          selected={section}
          onChange={(key) => update({}, key)}
        />
        {reporting && <Toolbar ctx={ctx} f={f} update={update} />}
      </div>
      {reporting && (
        <>
          <div className="cost-filters">
            {Object.entries({ ...fieldNames, ...exact }).map(([key, value]) => {
              const field = key as keyof Filters;
              if (key === "workspace_id" || key === "traffic" || !f[field])
                return null;
              const text = String(f[field]);
              const names = controls.data?.subjects[key];
              function groupLabel() {
                if (text === "~unattributed") return "Unattributed";
                return names && Object.hasOwn(names, text) ? names[text] : text;
              }
              return (
                <Button
                  key={key}
                  onClick={() => update({ [field]: undefined })}
                >
                  {value} · {groupLabel()}
                  <Icon icon={X} />
                </Button>
              );
            })}
            <Updated time={query.data?.as_of} />
          </div>
          <Warning error={query.error} />
          {query.isPending && <p>Loading costs…</p>}
          {data?.incomplete && (
            <p className="cost-note">
              Incomplete history. Coverage starts {calendar(data.history_since)}{" "}
              or when recording began. Individual call details are retained for
              35 days.
            </p>
          )}
          {data && <Headline s={data.current} update={update} />}
          {section === "summary" && data && (
            <Breakdown data={data} f={f} scoped={scoped} update={update} />
          )}
          {section === "calls" && (
            <Calls key={params(f)} ctx={ctx} filters={f} />
          )}
        </>
      )}
      {!reporting && <Warning error={controls.error} />}
      {section === "statements" && scoped && controls.data && (
        <Statements ctx={ctx} controls={controls.data} />
      )}
    </div>
  );
}
