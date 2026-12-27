"use client";

import { organizationHref } from "@/lib/navigation";
import { confirmed } from "@/ui/feedback";

import { useDialogPath } from "@/lib/dialog-path";
import { useMutation } from "@tanstack/react-query";
import { Pencil, Plus } from "lucide-react";
import {
  deleteAccountBudget,
  deleteWorkspaceBudget,
  type BudgetStatus,
} from "@/lib/api/generated";
import { Button, Icon, Link } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { Confirm } from "@/ui/organisms/confirm";
import { Table } from "@/ui/organisms/table";
import { PageHeader } from "@/ui/organisms/page-header";
import {
  usd,
  useRefreshCosts,
  useControls,
  type Scope,
} from "@/features/costs/shared";
import { Warning } from "@/features/costs/warning";
import {
  countingModes,
  kinds,
  modes,
  label,
  unitName,
  resetDate,
} from "./policy";
import { useSubscriptions, changeWindow } from "./subscription-budgets";
import type { WindowBudget } from "./subscription-limits";
import { duration } from "@/lib/quota";
import { BudgetMeter, UsageMeter } from "./budget-meter";
import { BudgetEditor } from "./budget-editor";

type Row = BudgetStatus | WindowBudget;
function budgetKey(b: Row) {
  return "subscription" in b
    ? "quota:" + b.subscription.name + ":" + b.minutes
    : b.id;
}
function editPath(row: Row) {
  return "/budgets/" + encodeURIComponent(budgetKey(row)) + "/edit";
}
function cadence(b: Row) {
  if ("subscription" in b) return duration(+b.minutes);
  const n = b.period_count ?? 1;
  return "Every " + (n === 1 ? "" : n + " ") + unitName(b.period, n);
}

export function BudgetPage({ ctx }: Readonly<{ ctx: Scope }>) {
  const editable = ctx.account.account.role !== "member";
  const { path, open, close } = useDialogPath("/budgets");
  const { rows } = useSubscriptions(ctx);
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
  const editing =
    path === "/budgets/add"
      ? "new"
      : data && [...data.budgets, ...rows].find((b) => editPath(b) === path);
  const actions = (b: Row, name: string) => (
    <div className="actions">
      <IconButton
        label={"Edit budget for " + name + " · " + cadence(b)}
        icon={Pencil}
        variant="quiet"
        onClick={() => open(editPath(b))}
      />
      <Confirm
        compact
        label="Delete budget"
        title={
          "Delete budget for " +
          name +
          ("subscription" in b ? " · " + cadence(b) : "")
        }
        busy={remove.isPending || ctx.busy}
        action={async () => {
          try {
            if ("subscription" in b) {
              return await changeWindow(ctx, b);
            }
            await remove.mutateAsync(b);
            confirmed("Budget deleted.");
            await refresh();
            return undefined;
          } catch (e) {
            return e instanceof Error ? e.message : "Could not delete budget.";
          }
        }}
      >
        {"subscription" in b
          ? "Remove the " +
            cadence(b) +
            " limit for this subscription? Other limits stay in place."
          : "This removes the spending policy. Past calls and recorded charges stay in your report."}
      </Confirm>
    </div>
  );
  const add = (
    <Button
      variant="primary"
      disabled={!data}
      onClick={() => open("/budgets/add")}
    >
      <Icon icon={Plus} />
      New budget
    </Button>
  );
  return (
    <>
      <PageHeader title="Budgets" action={editable && add} />
      <p>
        {scoped ? (
          <>
            All metered requests share the workspace limits, including API
            requests, Playground and jobs.{" "}
            <Link href={organizationHref("/budgets")}>Account budgets</Link>{" "}
            also apply.
          </>
        ) : (
          "Set spending limits across your account or choose a workspace, provider or model."
        )}
      </p>
      <Warning error={error} />
      {isPending && <output className="status-block">Loading budgets…</output>}
      {data && (
        <Table<Row>
          rows={[...data.budgets, ...rows]}
          rowId={budgetKey}
          compact={rows.length > 0}
          label="budgets"
          columns={[
            {
              label: "Target",
              value: (b) => {
                if ("subscription" in b)
                  return [b.subscription.title, b.description, cadence(b)].join(
                    " ",
                  );
                return [
                  label(data, b),
                  b.provider ? data.subjects.provider[b.provider] : "",
                  kinds[b.scope],
                  cadence(b),
                ].join(" ");
              },
              render: (b) =>
                "subscription" in b ? (
                  <>
                    <b>
                      <Link href={b.subscription.url}>
                        {b.subscription.title}
                      </Link>
                    </b>
                    <small>{b.description}</small>
                  </>
                ) : (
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
              render: (b) =>
                "subscription" in b ? (
                  modes[b.mode]
                ) : (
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
              label: rows.length ? "Usage / limit" : "Spend / limit",
              value: (b) =>
                "subscription" in b ? (b.used ?? -1) : Number(b.spent),
              render: (b) => {
                if ("subscription" in b) {
                  if (b.used == null) return "Unknown / " + b.limit + "%";
                  return (
                    <UsageMeter
                      quota
                      name={b.subscription.title + " " + cadence(b)}
                      used={b.used}
                      limit={b.limit}
                      amount={b.used + "% / " + b.limit + "%"}
                    />
                  );
                }
                return <BudgetMeter budget={b} name={label(data, b)} />;
              },
            },
            ...(data.budgets.length || !rows.length
              ? [
                  {
                    label: "Reserved",
                    value: (b: Row) =>
                      "subscription" in b ? 0 : Number(b.reserved),
                    render: (b: Row) =>
                      "subscription" in b ? "—" : usd(b.reserved),
                  },
                ]
              : []),
            {
              label: "Remaining",
              value: (b) =>
                "subscription" in b
                  ? b.limit - (b.used ?? 0)
                  : Number(b.available),
              render: (b) => {
                if ("subscription" in b) {
                  if (b.used == null) return "—";
                  return Math.max(0, b.limit - b.used) + "%";
                }
                return usd(b.available);
              },
            },
            {
              label: "Next reset",
              value: (b) => b.reset ?? 0,
              render: (b) => (b.reset ? resetDate(b.reset) : "—"),
            },
            ...(editable
              ? [
                  {
                    label: "Actions",
                    rowAction: true,
                    render: (b: Row) =>
                      actions(
                        b,
                        "subscription" in b
                          ? b.subscription.title
                          : label(data, b),
                      ),
                  },
                ]
              : []),
          ]}
          empty="No budgets set."
        />
      )}
      {editable && data && editing && (
        <BudgetEditor
          ctx={ctx}
          existing={
            editing === "new" || "subscription" in editing ? undefined : editing
          }
          subscription={
            editing !== "new" && "subscription" in editing ? editing : undefined
          }
          controls={data}
          close={close}
        />
      )}
    </>
  );
}
