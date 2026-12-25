"use client";

import { WorkspaceFilter } from "@/components/workspace/workspace-filter";
import { useState } from "react";
import { Download } from "lucide-react";
import { Button, Icon, Input } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { workspaceFetch } from "@/lib/api/request";
import {
  getExportAccountCostsUrl,
  getExportWorkspaceCostsUrl,
  GetAccountCostsPeriod,
} from "@/lib/api/generated";
import {
  calendar,
  seconds,
  type Scope,
  type Filters,
} from "@/components/costs/shared";
import { Warning } from "@/components/costs/warning";
import { windows, type Update } from "./filters";

export function Toolbar({
  ctx,
  f,
  update,
}: Readonly<{
  ctx: Scope;
  f: Filters;
  update: Update;
}>) {
  const scoped = "owner" in ctx.data;
  const [exporting, setExporting] = useState(false);
  const [failure, setFailure] = useState<unknown>();
  async function download() {
    setFailure(null);
    setExporting(true);
    try {
      const url = (
        scoped ? getExportWorkspaceCostsUrl : getExportAccountCostsUrl
      )(f);
      const r = await workspaceFetch(url);
      if (!r.ok) throw new Error((await r.json()).detail ?? "Export failed.");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await r.blob());
      a.download = "gateway-costs.csv";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch (e) {
      setFailure(e);
    } finally {
      setExporting(false);
    }
  }
  return (
    <>
      <div className="cost-toolbar">
        {!scoped && (
          <WorkspaceFilter
            workspaces={ctx.account.workspaces}
            value={f.workspace_id}
            onChange={(workspace_id) => update({ workspace_id })}
          />
        )}
        <Select
          aria-label="Cost period"
          value={f.period}
          onChange={(e) => {
            const period = e.target.value as GetAccountCostsPeriod;
            const today = seconds(calendar(Date.now() / 1000));
            update({
              period,
              start: period === "custom" ? today - 6 * 86400 : undefined,
              end: period === "custom" ? today + 86400 : undefined,
            });
          }}
        >
          {Object.entries(windows).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </Select>
        {f.period === "custom" && f.end != null && f.start != null && (
          <>
            <Input
              type="date"
              aria-label="From UTC"
              value={calendar(f.start)}
              max={calendar(f.end - 1)}
              onChange={(e) => {
                if (e.target.value) update({ start: seconds(e.target.value) });
              }}
            />
            <span>–</span>
            <Input
              type="date"
              aria-label="Through UTC"
              min={calendar(f.start)}
              value={calendar(f.end - 1)}
              onChange={(e) => {
                if (e.target.value)
                  update({ end: seconds(e.target.value) + 86400 });
              }}
            />
          </>
        )}
        <small>UTC</small>
        <Select
          aria-label="Cost traffic"
          value={f.traffic ?? "all"}
          onChange={(e) =>
            update({ traffic: e.target.value as Filters["traffic"] })
          }
        >
          <option value="all">All traffic</option>
          <option value="live">Live only</option>
          <option value="evaluation">Evaluations only</option>
        </Select>
        <Button onClick={download} disabled={exporting}>
          <Icon icon={Download} />
          {exporting ? "Exporting…" : "Export calls"}
        </Button>
      </div>
      <Warning error={failure} />
    </>
  );
}
