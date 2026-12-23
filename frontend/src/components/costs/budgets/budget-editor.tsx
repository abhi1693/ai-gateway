"use client";

import { confirmed } from "@/components/notifications";

import {
  subscriptionAccounts,
  SubscriptionForm,
  type WindowBudget,
  changeWindow,
} from "./subscription-budgets";
import { AmountField } from "@/components/costs/amount-field";
import { Dialog } from "@/ui/organisms/dialog";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { CalendarClock } from "lucide-react";
import {
  createAccountBudget,
  createWorkspaceBudget,
  updateAccountBudget,
  updateWorkspaceBudget,
  type BudgetPolicy,
  type BudgetStatus,
  type CostControls,
} from "@/lib/api/generated";
import { Form, Button, Icon, Input, Select } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { useRefreshCosts, type Scope } from "@/components/costs/shared";
import { Warning } from "@/components/costs/warning";
import {
  type Counting,
  countingHints,
  countingModes,
  type Kind,
  kinds,
  modes,
  tidy,
  label,
  type Unit,
  unitName,
  resetDate,
} from "./policy";

const maxCount = { hour: 840, day: 365, month: 12 };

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

export function BudgetEditor({
  ctx,
  existing,
  controls,
  subscription,
  close,
}: {
  ctx: Scope;
  existing?: BudgetStatus;
  controls: CostControls;
  subscription?: WindowBudget;
  close: () => void;
}) {
  const [selected, select] = useState(subscription?.subscription.name);
  const [error, setError] = useState<string>();
  const accounts = subscriptionAccounts(ctx);
  const current = accounts.find((a) => a.name === selected);
  const scoped = "owner" in ctx.data;
  const [scope, setScope] = useState<Kind>(
    existing?.scope ?? (scoped ? "workspace" : "account"),
  );
  const [mode, setMode] = useState<BudgetPolicy["mode"]>(
    subscription?.mode ?? existing?.mode ?? "track",
  );
  const [counting, setCounting] = useState<Counting>(
    existing?.token_counting ?? "estimated",
  );
  const [margin, setMargin] = useState(
    String(existing?.safety_margin_pct ?? 10),
  );
  const [period, setPeriod] = useState<Unit>(existing?.period ?? "month");
  const [countText, setCount] = useState(String(existing?.period_count ?? 1));
  const count = Number(countText);
  const [provider, setProvider] = useState(existing?.provider ?? "");
  const refresh = useRefreshCosts();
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
      confirmed(existing ? "Budget updated." : "Budget created.");
    },
  });
  const choices =
    scope === "model" && provider
      ? (controls.models_by_provider?.[provider] ?? []).map((m) => [m, m])
      : Object.entries(controls.subjects[scope] ?? {});
  const hidden = scope === "account" || (scoped && scope === "workspace");
  const unavailable = !existing && !hidden && choices.length === 0;
  const target = (
    <Field
      label="Applies to"
      hint={
        !selected && scope === "workspace"
          ? "Covers all metered requests in the selected workspace."
          : undefined
      }
    >
      {(props) => (
        <Select
          {...props}
          value={selected ? "subscription" : scope}
          onChange={(e) => {
            if (e.target.value === "subscription") {
              select(accounts[0]?.name);
              return;
            }
            select(undefined);
            setScope(e.target.value as Kind);
            setProvider("");
          }}
          disabled={!!existing || !!subscription}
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
          {accounts.length > 0 && (
            <option value="subscription">Subscription</option>
          )}
        </Select>
      )}
    </Field>
  );
  return (
    <Dialog
      className="workspace-form budget-form"
      title={subscription || existing ? "Edit budget" : "New budget"}
      busy={save.isPending || ctx.busy}
      onDismiss={close}
    >
      {current && !subscription ? (
        <SubscriptionForm
          ctx={ctx}
          subscription={current}
          select={select}
          close={close}
          scope={target}
        />
      ) : (
        <Form
          onSubmit={async (values) => {
            if (subscription) {
              const message = await changeWindow(ctx, subscription, {
                mode,
                limit: Number(values.get("amount")),
              });
              if (message) setError(message);
              else close();
              return;
            }
            if (unavailable) return;

            save.mutate({
              scope,
              subject:
                existing?.subject ??
                (hidden ? choices[0][0] : String(values.get("subject")).trim()),
              mode,
              token_counting: counting,
              safety_margin_pct:
                mode === "enforce" && counting !== "estimated"
                  ? Number(margin)
                  : (existing?.safety_margin_pct ?? 10),
              period,
              period_count: count,
              provider: scope === "model" && provider ? provider : null,
              limit_usd: String(values.get("amount")).trim(),
            });
          }}
        >
          {target}
          {subscription ? (
            <SubscriptionFields row={subscription} />
          ) : (
            <>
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
                      <Input
                        {...props}
                        readOnly
                        value={label(controls, existing)}
                      />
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
                  <AmountField
                    label="Limit in USD"
                    placeholder="50.00"
                    defaultValue={existing ? tidy(existing.limit_usd) : ""}
                  />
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
            </>
          )}
          <Field
            label="When the limit is reached"
            hint={
              mode === "enforce"
                ? subscription
                  ? "Stop direct requests and let aliases switch to another eligible account."
                  : "Block requests whose maximum cost is unknown or exceeds the remaining budget."
                : "Keep serving requests after the limit is reached."
            }
          >
            {(props) => (
              <Select
                {...props}
                value={mode}
                onChange={(e) =>
                  setMode(e.target.value as BudgetPolicy["mode"])
                }
              >
                {Object.entries(modes).map(([id, text]) => (
                  <option key={id} value={id}>
                    {text}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          {!subscription && mode === "enforce" && (
            <Field
              label="Input token counting"
              hint={
                countingHints[counting] +
                (counting === "estimated"
                  ? ""
                  : " Available for OpenAI and Anthropic text calls. If counting is unavailable, the local estimate applies.")
              }
            >
              {(props) => (
                <Select
                  {...props}
                  value={counting}
                  onChange={(e) => setCounting(e.target.value as Counting)}
                >
                  {Object.entries(countingModes).map(([id, text]) => (
                    <option key={id} value={id}>
                      {text}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          )}
          {!subscription && mode === "enforce" && counting !== "estimated" && (
            <Field
              label="Safety margin (%)"
              hint={
                margin &&
                Number.isInteger(Number(margin)) &&
                Number(margin) >= 0 &&
                Number(margin) <= 100
                  ? `For 1,000 input tokens, reserve for ${(1000 + Number(margin) * 10).toLocaleString("en-US")} plus the full output limit. Billing uses actual usage.`
                  : "Enter a whole percentage from 0 to 100."
              }
            >
              {(props) => (
                <Input
                  {...props}
                  type="number"
                  inputMode="numeric"
                  min="0"
                  max="100"
                  step="1"
                  required
                  value={margin}
                  onChange={(e) => setMargin(e.target.value)}
                />
              )}
            </Field>
          )}
          <Warning error={error ? new Error(error) : save.error} />
          <div className="actions">
            <Button
              type="button"
              disabled={save.isPending || ctx.busy}
              onClick={close}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              variant="primary"
              disabled={save.isPending || ctx.busy || unavailable}
            >
              {save.isPending || ctx.busy
                ? "Saving…"
                : existing || subscription
                  ? "Save changes"
                  : "Create budget"}
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  );
}

function SubscriptionFields({ row }: { row: WindowBudget }) {
  const minutes = Number(row.minutes);
  const window =
    minutes % 1440 === 0
      ? minutes / 1440 + (minutes === 1440 ? " day" : " days")
      : minutes % 60 === 0
        ? minutes / 60 + (minutes === 60 ? " hour" : " hours")
        : minutes + (minutes === 1 ? " minute" : " minutes");
  return (
    <>
      <Field label="Provider account">
        {(props) => (
          <Input {...props} readOnly value={row.subscription.title} />
        )}
      </Field>
      <div className="budget-amount">
        <div className="cost-pair">
          <Field label="Limit (%)">
            {(props) => (
              <Input
                {...props}
                type="number"
                name="amount"
                required
                min={1}
                max={100}
                step={1}
                inputMode="numeric"
                defaultValue={row.limit}
              />
            )}
          </Field>
          <Field label="Reset every">
            {(props) => <Input {...props} readOnly value={window} />}
          </Field>
        </div>
        <small id="budget-next-reset">
          <Icon icon={CalendarClock} />
          {row.used == null ? "Usage unavailable" : row.used + "% used"}
          {row.reset ? " · Next reset " + resetDate(row.reset) : ""}
        </small>
      </div>
    </>
  );
}
