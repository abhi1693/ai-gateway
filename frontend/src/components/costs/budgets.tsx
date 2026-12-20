"use client";
import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { CalendarClock, Pencil, Plus, X } from "lucide-react";
import {
  createAccountBudget,
  createWorkspaceBudget,
  updateAccountBudget,
  updateWorkspaceBudget,
  deleteAccountBudget,
  deleteWorkspaceBudget,
  type BudgetPolicy,
  type BudgetStatus,
  type CostControls,
} from "@/lib/api/generated";
import {
  Button,
  Icon,
  IconButton,
  Input,
  Link,
  Progress,
  Select,
} from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { Confirm } from "@/ui/organisms/confirm";
import { Table } from "@/ui/organisms/table";
import { Account, Workspace } from "../workspace";
import { PageHeader } from "@/ui/templates/workspace-layout";
import {
  dimensions,
  usd,
  useRefreshCosts,
  useControls,
  type Scope,
  Warning,
} from "./shared";

type Kind = BudgetPolicy["scope"];
const kinds: Record<Kind, string> = {
  account: "Account",
  workspace: "Workspace",
  provider: "Provider",
  connection: dimensions.connection,
  model: "Model",
  token: "API token",
  route: "Route",
  pool: "Pool",
};
const modes = { track: "Track only", enforce: "Enforce" };
export const pattern = "(0|[1-9][0-9]{0,11})(\\.[0-9]{1,12})?";
export const tidy = (value: string) =>
  value.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
function label(choices: CostControls, b: BudgetStatus) {
  const key = b.subject ?? "";
  const options = choices.subjects[b.scope];
  return options && Object.hasOwn(options, key)
    ? options[key]
    : key || kinds[b.scope];
}

function BudgetMeter({
  budget: b,
  name,
}: {
  budget: BudgetStatus;
  name: string;
}) {
  // Base the meter on settled spend. In-flight reservations have a separate column.
  const used = Number(b.spent);
  const limit = Number(b.limit_usd);
  const percent = Number(((100 * used) / limit).toFixed(9));
  const tone =
    used >= limit
      ? "limit"
      : percent >= 90
        ? "high"
        : percent >= 80
          ? "warning"
          : "normal";
  const amount = usd(b.spent) + " / " + usd(b.limit_usd);
  const pct = (n: number) =>
    n > 0 && n < 0.1
      ? "<0.1%"
      : n.toLocaleString(undefined, { maximumFractionDigits: 1 }) + "%";
  const status =
    used > limit
      ? pct(percent - 100) + " over"
      : used === limit
        ? "At limit"
        : percent > 99.94
          ? "<100% used"
          : pct(percent) + " used";
  return (
    <div className="budget-meter" data-tone={tone}>
      <div>
        <span>{amount}</span>
        <strong>{status}</strong>
      </div>
      <Progress
        label={"Spend against " + name}
        value={percent}
        tone={tone}
        valueText={amount + ", " + status}
      />
    </div>
  );
}

type Unit = BudgetPolicy["period"];
const maxCount = { hour: 840, day: 365, month: 12 };
const unitName = (unit: Unit, count: number) => unit + (count === 1 ? "" : "s");
function cadence(b: BudgetStatus) {
  const n = b.period_count ?? 1;
  return "Every " + (n === 1 ? "" : n + " ") + unitName(b.period, n);
}
function nextReset(unit: Unit, count: number) {
  if (!Number.isInteger(count) || count < 1 || count > maxCount[unit])
    return "Choose 1 to " + maxCount[unit] + " " + unit + "s.";
  const now = new Date();
  let next;
  if (unit === "month") {
    const month = (now.getUTCFullYear() - 1970) * 12 + now.getUTCMonth();
    next = Date.UTC(1970, month - (month % count) + count, 1);
  } else {
    // Fixed UTC intervals aligned with the server, Monday for whole weeks.
    const span = count * (unit === "day" ? 86400 : 3600) * 1000;
    const origin = 4 * 86400000;
    next = origin + (Math.floor((now.getTime() - origin) / span) + 1) * span;
  }
  return "Next reset " + resetDate(next / 1000);
}
function resetDate(seconds: number) {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
    timeZoneName: "short",
  });
}
function Editor({
  ctx,
  existing,
  controls,
  close,
}: {
  ctx: Scope;
  existing?: BudgetStatus;
  controls: CostControls;
  close: () => void;
}) {
  const scoped = "owner" in ctx.data;
  const [scope, setScope] = useState<Kind>(
    existing?.scope ?? (scoped ? "workspace" : "account"),
  );
  const [mode, setMode] = useState<BudgetPolicy["mode"]>(
    existing?.mode ?? "track",
  );
  const [period, setPeriod] = useState<Unit>(existing?.period ?? "month");
  const [countText, setCount] = useState(String(existing?.period_count ?? 1));
  const count = Number(countText);
  const [provider, setProvider] = useState(existing?.provider ?? "");
  const ref = useRef<HTMLDialogElement>(null);
  const refresh = useRefreshCosts();
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  const save = useMutation({
    mutationFn: async (body: BudgetPolicy) => {
      if (existing)
        return (scoped ? updateWorkspaceBudget : updateAccountBudget)(
          existing.id,
          { ...body, revision: existing.revision },
          ctx.options,
        );
      return (scoped ? createWorkspaceBudget : createAccountBudget)(
        body,
        ctx.options,
      );
    },
    onSuccess: async () => {
      await refresh();
      close();
    },
  });
  const choices =
    scope === "model" && provider
      ? (controls.models_by_provider?.[provider] ?? []).map((m) => [m, m])
      : Object.entries(controls.subjects[scope] ?? {});
  const hidden = scope === "account" || (scoped && scope === "workspace");
  const unavailable = !existing && !hidden && choices.length === 0;
  return (
    <dialog
      ref={ref}
      className="workspace-form budget-form"
      aria-labelledby="budget-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!save.isPending) close();
      }}
    >
      <div className="dialog-heading">
        <h2 id="budget-title">{existing ? "Edit budget" : "New budget"}</h2>
        <IconButton
          label="Close"
          icon={X}
          disabled={save.isPending}
          onClick={close}
        />
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (unavailable) return;
          const values = new FormData(e.currentTarget);
          save.mutate({
            scope,
            subject:
              existing?.subject ??
              (hidden ? choices[0][0] : String(values.get("subject")).trim()),
            mode,
            period,
            period_count: count,
            provider: scope === "model" && provider ? provider : null,
            limit_usd: String(values.get("amount")).trim(),
          });
        }}
      >
        <Field
          label="Applies to"
          hint={
            scope === "workspace"
              ? "Covers all metered requests in the selected workspace."
              : undefined
          }
        >
          {(props) => (
            <Select
              {...props}
              value={scope}
              onChange={(e) => {
                setScope(e.target.value as Kind);
                setProvider("");
              }}
              disabled={!!existing}
            >
              {(Object.keys(kinds) as Kind[])
                .filter((k) => controls.subjects[k])
                .map((k) => (
                  <option
                    key={k}
                    value={k}
                    disabled={
                      k !== "model" && !Object.keys(controls.subjects[k]).length
                    }
                  >
                    {kinds[k]}
                  </option>
                ))}
            </Select>
          )}
        </Field>
        {scope === "model" && (
          <Field label="Provider">
            {(props) => (
              <Select
                {...props}
                value={provider}
                disabled={!!existing}
                onChange={(e) => setProvider(e.target.value)}
              >
                <option value="">All providers</option>
                {Object.entries(controls.subjects.provider ?? {}).map(
                  ([id, name]) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ),
                )}
              </Select>
            )}
          </Field>
        )}
        {!hidden && (
          <Field
            label={kinds[scope]}
            hint={
              unavailable && scope === "model"
                ? "No models available. Refresh your provider catalog in Models or choose another provider."
                : undefined
            }
          >
            {(props) =>
              existing ? (
                <Input {...props} readOnly value={label(controls, existing)} />
              ) : (
                <Select
                  {...props}
                  key={scope + provider}
                  name="subject"
                  disabled={unavailable}
                  required
                  defaultValue=""
                >
                  <option value="" disabled>
                    {unavailable
                      ? "No choices available"
                      : scope === "model"
                        ? "Choose a model"
                        : "Choose a target"}
                  </option>
                  {choices.map(([id, name]) => (
                    <option key={id} value={id}>
                      {name}
                      {scope === "token" ? " · " + id.slice(0, 8) : ""}
                    </option>
                  ))}
                </Select>
              )
            }
          </Field>
        )}
        <div className="budget-amount">
          <div className="cost-pair">
            <Field label="Limit in USD">
              {(props) => (
                <Input
                  {...props}
                  name="amount"
                  inputMode="decimal"
                  pattern={pattern}
                  defaultValue={existing ? tidy(existing.limit_usd) : ""}
                  required
                  placeholder="50.00"
                />
              )}
            </Field>
            <Field label="Reset every">
              {(props) => (
                <div className="budget-interval">
                  <Input
                    {...props}
                    type="number"
                    min="1"
                    max={maxCount[period]}
                    aria-describedby="budget-next-reset"
                    step="1"
                    required
                    inputMode="numeric"
                    value={countText}
                    onChange={(e) => setCount(e.target.value)}
                  />
                  <Select
                    aria-label="Reset unit"
                    aria-describedby="budget-next-reset"
                    value={period}
                    onChange={(e) => setPeriod(e.target.value as Unit)}
                  >
                    {(["hour", "day", "month"] as const).map((u) => (
                      <option key={u} value={u}>
                        {unitName(u, count)}
                      </option>
                    ))}
                  </Select>
                </div>
              )}
            </Field>
          </div>
          <small id="budget-next-reset" aria-live="polite">
            <Icon icon={CalendarClock} />
            {nextReset(period, count)}
          </small>
        </div>
        <Field
          label="When the limit is reached"
          hint={
            mode === "enforce"
              ? "Block requests whose maximum cost is unknown or exceeds the remaining budget."
              : "Keep serving requests after the limit is reached."
          }
        >
          {(props) => (
            <Select
              {...props}
              value={mode}
              onChange={(e) => setMode(e.target.value as BudgetPolicy["mode"])}
            >
              {Object.entries(modes).map(([id, text]) => (
                <option key={id} value={id}>
                  {text}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Warning error={save.error} />
        <div className="actions">
          <Button type="button" disabled={save.isPending} onClick={close}>
            Cancel
          </Button>
          <Button variant="primary" disabled={save.isPending || unavailable}>
            {save.isPending
              ? "Saving…"
              : existing
                ? "Save changes"
                : "Create budget"}
          </Button>
        </div>
      </form>
    </dialog>
  );
}

export function AccountBudgets() {
  return (
    <Account title="Budgets" customHeader>
      {(ctx) => <BudgetPage ctx={ctx} />}
    </Account>
  );
}
export function WorkspaceBudgets() {
  return (
    <Workspace title="Budgets" customHeader>
      {(ctx) => <BudgetPage ctx={ctx} />}
    </Workspace>
  );
}

function BudgetPage({ ctx }: { ctx: Scope }) {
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
            { label: "Policy", value: (b) => modes[b.mode] },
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
          empty="No budgets set. All usage is tracked automatically."
        />
      )}
      {data && editing && (
        <Editor
          ctx={ctx}
          existing={editing === "new" ? undefined : editing}
          controls={data}
          close={close}
        />
      )}
    </>
  );
}
