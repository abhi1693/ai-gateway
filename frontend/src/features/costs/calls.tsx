"use client";

import { canManage } from "@/features/workspace/context";
import { Checkbox } from "@/ui/molecules/fields";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  getGetAccountChargesQueryOptions,
  getGetWorkspaceChargesQueryOptions,
  type CallCost,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { Button, Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Pager } from "@/ui/organisms/pager";
import { Table } from "@/ui/organisms/table";
import { traceLink } from "@/features/monitoring/links";
import { date, label } from "@/features/monitoring/format";
import { Warning } from "./warning";
import { usd, type Filters, type Scope } from "./shared";
import { Corrections } from "./corrections";
import { Receipt } from "./receipt";

export function Calls({
  ctx,
  filters,
}: Readonly<{ ctx: Scope; filters: Filters }>) {
  const scoped = "owner" in ctx.data;
  const role = ctx.account.account.role;
  const editable = scoped && canManage(role);
  const [page, setPage] = useState(1);
  const [sort, setSort] = useState<"recent" | "cost">("recent");
  const [active, setActive] = useState<CallCost>();
  const [selected, setSelected] = useState<string[]>([]);
  const options = scoped
    ? getGetWorkspaceChargesQueryOptions({ ...filters, page, sort })
    : getGetAccountChargesQueryOptions({ ...filters, page, sort });
  const q = useQuery({ ...options, ...poll(15_000) });
  const rows = q.data?.items ?? [];
  const chosen = rows.filter((x) => selected.includes(x.id));
  const entry = rows.find((r) => r.id === active?.id) ?? active;
  const move = (next: number) => {
    setActive(undefined);
    setSelected([]);
    setPage(next);
  };
  return (
    <>
      <Warning error={q.error} />
      {q.data?.incomplete && (
        <p className="cost-note">
          Individual calls cover the last 35 days. Earlier dates are available
          as daily totals.
          {!scoped && " Deleting a workspace removes its individual calls."}
        </p>
      )}
      {entry && (
        <div className="cost-open">
          <Button onClick={() => setActive(undefined)}>Close details</Button>
          <Receipt ctx={ctx} entry={entry} />
        </div>
      )}
      <section className="account-panel">
        <div className="cost-heading">
          <h2>Provider calls</h2>
          <Select
            aria-label="Call order"
            value={sort}
            onChange={(e) => {
              move(1);
              setSort(e.target.value as typeof sort);
            }}
          >
            <option value="recent">Most recent</option>
            <option value="cost">Highest charge</option>
          </Select>
        </div>
        <Table<CallCost>
          label="provider charges"
          rows={rows}
          rowId={(x) => x.id}
          pager={
            <Pager
              pageIndex={page - 1}
              setPage={(index) => move(index + 1)}
              hasNext={!!q.data?.more}
            />
          }
          empty={
            q.isPending ? "Loading charges…" : "No calls match these filters."
          }
          columns={[
            ...(editable
              ? [
                  {
                    label: "Reprice",
                    render: (c: CallCost) =>
                      c.channel === "api" &&
                      !["pending", "reported"].includes(c.state) &&
                      !Number(c.reserved) &&
                      ![
                        "Provider evidence",
                        "OpenRouter credits",
                        "xAI usage",
                      ].includes(c.basis ?? "") && (
                        <Checkbox
                          aria-label={"Reprice " + c.id}
                          checked={selected.includes(c.id)}
                          onChange={(e) =>
                            setSelected(
                              e.target.checked
                                ? [...selected, c.id]
                                : selected.filter((id) => id !== c.id),
                            )
                          }
                        />
                      ),
                  },
                ]
              : []),
            {
              label: "Date",
              render: (c) => (
                <>
                  {date(c.created)}
                  <small>
                    {scoped
                      ? label(c.source)
                      : ctx.account.workspaces.find((w) => w.id === c.owner)
                          ?.name}
                  </small>
                </>
              ),
            },
            {
              label: "Model",
              render: (c) => (
                <>
                  <Button
                    variant="quiet"
                    className="cost-action"
                    aria-expanded={entry?.id === c.id}
                    onClick={() => {
                      setActive(entry?.id === c.id ? undefined : c);
                      requestAnimationFrame(() =>
                        document
                          .querySelector(".cost-open")
                          ?.scrollIntoView({ block: "nearest" }),
                      );
                    }}
                  >
                    {c.model}
                  </Button>
                  <small>
                    {c.provider ?? "Unattributed"} ·{" "}
                    {c.connection ?? "Unattributed"}
                  </small>
                </>
              ),
            },
            {
              label: "Role",
              render: (c) => (
                <>
                  {c.role === "answer" && c.ordinal > 0
                    ? "Retry " + c.ordinal
                    : label(c.role)}
                  <small>
                    {c.alias ?? c.operation}
                    {c.benchmark ? " · Evaluation" : ""}
                  </small>
                </>
              ),
            },
            {
              label: "Outcome",
              render: (c) => {
                if (c.success == null) return "Pending";
                if (c.success) return "Succeeded";
                return "Failed";
              },
            },
            {
              label: "Pricing",
              render: (c) => (
                <>
                  {label(c.state)}
                  <small>{c.reason ?? c.basis}</small>
                </>
              ),
            },
            { label: "USD", render: (c) => <b>{usd(c.usd)}</b> },
            { label: "Reserved", render: (c) => usd(c.reserved) },
            {
              label: "Log",
              render: (c) =>
                role === "billing" || c.source === "socket" ? (
                  "—"
                ) : (
                  <Link
                    href={traceLink(c.trace_id, {
                      workspace_id: scoped ? undefined : c.owner,
                      mode: c.benchmark ? "evaluation" : "live",
                    })}
                  >
                    Trace
                  </Link>
                ),
            },
          ]}
        />
        {editable && !!chosen.length && (
          <Corrections
            key={chosen.map((x) => x.id + x.revision).join()}
            ctx={ctx}
            selection={chosen}
          />
        )}
      </section>
    </>
  );
}
