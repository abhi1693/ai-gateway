import { Button, Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { display, price } from "./specifications";
import { href, type Model } from "@/features/models/workspace-models";
import { RefreshCw } from "lucide-react";
import { Table } from "@/ui/organisms/table";
import { canManage, type Context } from "@/features/workspace/context";
import { contextColumn, accessColumn } from "./model-columns";

export function WorkspaceModelTable({
  data,
  entries,
  names,
  filter,
  setFilter,
  loading,
  refreshing,
  refresh,
  actions,
}: Readonly<{
  data: Context["data"];
  entries: Model[];
  names: string[];
  filter: string;
  setFilter: (name: string) => void;
  loading: boolean;
  refreshing: boolean;
  refresh: () => void;
  actions: (model: Model, compact: boolean) => React.ReactNode;
}>) {
  return (
    <Table
      label="models"
      rowId={href}
      rows={entries.filter((m) => !filter || m.provider === filter)}
      href="/models"
      add={canManage(data.role) ? "Add rule" : undefined}
      empty={loading ? "Loading models…" : "No models available."}
      tools={
        <>
          <Select
            value={filter}
            aria-label="Filter by provider"
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="">All providers</option>
            {names.map((n) => (
              <option key={n}>{n}</option>
            ))}
          </Select>
          <Button disabled={refreshing} onClick={refresh}>
            <RefreshCw />
            Refresh
          </Button>
        </>
      }
      columns={[
        {
          label: "Model",
          value: (m) => m.name,
          render: (m) => (
            <>
              <Link href={href(m)}>{m.name}</Link>
              {data.providers[m.provider]?.provider_id === "typesafe" && (
                <small>Decision model</small>
              )}
              {m.defaults.length > 0 && (
                <small>Default for {m.defaults.join(", ")}</small>
              )}
              {!!m.info?.stale.length && <small>Stale data</small>}
              {!m.visible && <small>Outside current catalog</small>}
            </>
          ),
        },
        { label: "Provider account", value: (m) => m.provider },
        contextColumn,
        {
          label: "In / out per 1M",
          value: (m) => Number(m.info?.values.input_usd ?? -1),
          render: (m) => price(m.info),
        },
        {
          label: "Mean time · 24h",
          value: (m) => m.info?.windows["24h"]?.duration_ms ?? -1,
          render: (m) => display(m.info?.windows["24h"]?.duration_ms, " ms"),
        },
        {
          label: "Success · 24h",
          value: (m) => m.info?.windows["24h"]?.success_pct ?? -1,
          render: (m) => display(m.info?.windows["24h"]?.success_pct, "%"),
        },
        accessColumn,
        {
          label: "Rule",
          value: (m) => (m.explicit ? "Workspace" : "Automatic"),
        },
        ...(canManage(data.role)
          ? [
              {
                label: "Actions",
                rowAction: true,
                render: (m: Model) => actions(m, true),
              },
            ]
          : []),
      ]}
    />
  );
}
