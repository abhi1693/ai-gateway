"use client";

import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Pencil, Plus } from "lucide-react";
import {
  deleteAccountBudget,
  deleteWorkspaceBudget,
  type BudgetStatus,
} from "@/lib/api/generated";
import { Button, Icon, IconButton, Link } from "@/ui/atoms";
import { Confirm } from "@/ui/organisms/confirm";
import { Table } from "@/ui/organisms/table";
import { PageHeader } from "@/ui/templates/page-header";
import {
  usd,
  useRefreshCosts,
  useControls,
  type Scope,
} from "@/components/costs/shared";
import { Warning } from "@/components/costs/warning";
import {
  countingModes,
  kinds,
  modes,
  label,
  unitName,
  resetDate,
} from "./policy";
import { BudgetMeter } from "./budget-meter";
import { BudgetEditor } from "./budget-editor";

function cadence(b: BudgetStatus) {
  const n = b.period_count ?? 1;
  return "Every " + (n === 1 ? "" : n + " ") + unitName(b.period, n);
}

export function BudgetPage({ ctx }: { ctx: Scope }) {
  const [editing, edit] = useState<BudgetStatus | "new" | null>(null);
  const refresh = useRefreshCosts();
  const scoped = "owner" in ctx.data;
  const { data, error, isPending } = useControls(scoped, true, true);
  const remove = useMutation({
    mutationFn: (b: BudgetStatus) =>
      (scoped ? deleteWorkspaceBudget : deleteAccountBudget)(
        b.id,
        { revision: b.revision },
        ctx.options,
      ),
  });
  const close = () => edit(null);
  const actions = (b: BudgetStatus, name: string) => (
    <div className="actions">
      <IconButton
        label={"Edit budget for " + name + " · " + cadence(b)}
        icon={Pencil}
        variant="quiet"
        onClick={() => edit(b)}
      />
      <Confirm
        compact
        label="Delete budget"
        title={"Delete budget for " + name}
        busy={remove.isPending}
        action={async () => {
          try {
            await remove.mutateAsync(b);
            await refresh();
            return undefined;
          } catch (e) {
            return e instanceof Error ? e.message : "Could not delete budget.";
          }
        }}
      >
        This removes the spending policy. Past calls and recorded charges stay
        in your report.
      </Confirm>
    </div>
  );
  const add = (
    <Button variant="primary" disabled={!data} onClick={() => edit("new")}>
      <Icon icon={Plus} />
      New budget
    </Button>
  );
  return (
    <>
      <PageHeader title="Budgets" action={add} />
      <p>
        {scoped ? (
          <>
            All metered requests share the workspace limits, including API
            requests, Playground and jobs.{" "}
            <Link href="/account/budgets">Account budgets</Link> also apply.
          </>
        ) : (
          "Set spending limits across your account or choose a workspace, provider or model."
        )}
      </p>
      <Warning error={error} />
      {isPending && <p role="status">Loading budgets…</p>}
      {data && (
        <Table<BudgetStatus>
          rows={data.budgets}
          rowId={(b) => b.id}
          label="budgets"
          columns={[
            {
              label: "Target",
              value: (b) =>
                [
                  label(data, b),
                  b.provider ? data.subjects.provider[b.provider] : "",
                  kinds[b.scope],
                  cadence(b),
                ].join(" "),
              render: (b) => (
                <>
                  <b>{label(data, b)}</b>
                  <small>
                    {kinds[b.scope]}
                    {b.scope === "model" &&
                      " · " +
                        (b.provider
                          ? (data.subjects.provider[b.provider] ?? b.provider)
                          : "All providers")}
                  </small>
                </>
              ),
            },
            { label: "Reset", value: cadence },
            {
              label: "Policy",
              value: (b) => modes[b.mode],
              render: (b) => (
                <>
                  <span>{modes[b.mode]}</span>
                  {b.mode === "enforce" && (
                    <small>
                      {countingModes[b.token_counting ?? "estimated"]}
                      {b.token_counting &&
                        b.token_counting !== "estimated" &&
                        ` · +${b.safety_margin_pct ?? 10}%`}
                    </small>
                  )}
                </>
              ),
            },
            {
              label: "Spend / limit",
              value: (b) => Number(b.spent),
              render: (b) => <BudgetMeter budget={b} name={label(data, b)} />,
            },
            {
              label: "Reserved",
              value: (b) => Number(b.reserved),
              render: (b) => usd(b.reserved),
            },
            {
              label: "Remaining",
              value: (b) => Number(b.available),
              render: (b) => usd(b.available),
            },
            {
              label: "Next reset",
              value: (b) => b.reset,
              render: (b) => resetDate(b.reset),
            },
            {
              label: "Actions",
              rowAction: true,
              render: (b) => actions(b, label(data, b)),
            },
          ]}
          empty="No budgets set."
        />
      )}
      {data && editing && (
        <BudgetEditor
          ctx={ctx}
          existing={editing === "new" ? undefined : editing}
          controls={data}
          close={close}
        />
      )}
    </>
  );
}
