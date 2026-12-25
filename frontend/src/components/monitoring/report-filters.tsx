"use client";

import { WorkspaceFilter } from "@/components/workspace/workspace-filter";
import { Select } from "@/ui/molecules";
import type {
  GetAccountActivityParams as Filters,
  AccountInfo,
} from "@/lib/api/generated";
import { periods } from "./links";

export function ReportFilters({
  filters,
  update,
  workspaces,
  profile = false,
}: Readonly<{
  filters: Filters;
  update: (value: Filters) => void;
  workspaces?: AccountInfo["workspaces"];
  profile?: boolean;
}>) {
  return (
    <div className="report-filters">
      {!profile && workspaces && (
        <WorkspaceFilter
          workspaces={workspaces}
          value={filters.workspace_id}
          onChange={(workspace_id) => update({ workspace_id })}
        />
      )}
      <Select
        aria-label="Period"
        value={filters.period}
        onChange={(e) =>
          update({ period: e.target.value as Filters["period"] })
        }
      >
        {Object.entries(periods).map(([k, label]) => (
          <option key={k} value={k}>
            {label}
          </option>
        ))}
      </Select>
    </div>
  );
}
