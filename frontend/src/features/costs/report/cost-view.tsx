"use client";

import { Segments } from "@/ui/molecules/segments";
import { useState } from "react";
import { X } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import { Updated } from "@/features/monitoring/updated";
import { Statements } from "@/features/costs/statements";
import { Calls } from "@/features/costs/calls";
import {
  calendar,
  params,
  useControls,
  useCosts,
  type Scope,
  type Section,
  type Filters,
} from "@/features/costs/shared";
import { Warning } from "@/features/costs/warning";
import {
  accountSections,
  sections,
  fieldNames,
  exact,
  readCostFilters,
  type Update,
} from "./filters";
import { Toolbar } from "./toolbar";
import { Headline } from "./headline";
import { Breakdown } from "./breakdown";

export function CostView({
  ctx,
  onFilter,
}: Readonly<{
  ctx: Scope;
  onFilter: (value?: string | null) => void;
}>) {
  const scoped = "owner" in ctx.data;
  const [{ f, section }, set] = useState(() =>
    readCostFilters(location.search, scoped),
  );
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
        {reporting && (
          <Toolbar
            ctx={ctx}
            f={f}
            update={update}
            retained={data?.retained_workspaces}
          />
        )}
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
