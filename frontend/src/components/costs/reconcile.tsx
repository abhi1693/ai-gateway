"use client";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  addCostStatement,
  correctCharges,
  deleteCostStatement,
  useGetChargeHistory,
  useGetCostStatements,
  type CostControls,
  type CallCost,
  type Correction,
  type Evidence,
  type Statement,
} from "@/lib/api/generated";
import { Button, Input, Select, Textarea } from "@/ui/atoms";
import { Confirm } from "@/ui/organisms/confirm";
import { Field } from "@/ui/molecules/fields";
import { Table } from "@/ui/organisms/table";
import { date, label } from "../monitoring/shared";
import { pattern } from "./budgets";
import {
  calendar,
  seconds,
  usd,
  useRefreshCosts,
  Warning,
  type Scope,
} from "./shared";

function Adjustments({ entry }: { entry: CallCost }) {
  const history = useGetChargeHistory(entry.id);
  return (
    <div>
      <h3>Corrections</h3>
      <Warning error={history.error} />
      {history.data?.map((change) => (
        <p key={change.revision}>
          {date(change.created)} · {label(change.reason)} ·{" "}
          {usd(change.previous)} → {usd(change.updated)}
        </p>
      ))}
    </div>
  );
}

function csv(source: string): Evidence[] {
  const lines = source.trim().split(/\r?\n/);
  if (
    !lines.length ||
    lines.length > 251 ||
    lines[0].trim() !== "call_id,revision,reference,usd"
  )
    throw new Error("Use the four columns shown and up to 250 calls.");
  return lines.slice(1).map((line, i) => {
    const [call_id, revision, reference, amount, ...extra] = line
      .split(",")
      .map((s) => s.trim());
    if (
      !/^[a-f0-9]{32}$/.test(call_id) ||
      !Number.isSafeInteger(+revision) ||
      +revision < 1 ||
      !/^[a-zA-Z0-9_-]{1,200}$/.test(reference) ||
      !new RegExp("^" + pattern + "$").test(amount) ||
      extra.length
    )
      throw new Error("Check the values in row " + (i + 2) + ".");
    return { call_id, revision: +revision, reference, usd: amount };
  });
}

export function Corrections({
  ctx,
  entry,
  selection,
}: {
  ctx: Scope;
  entry?: CallCost;
  selection?: CallCost[];
}) {
  const refresh = useRefreshCosts();
  const [choice, setChoice] = useState<Correction["reason"]>(
    selection ? "apply_private_rates" : "provider_evidence",
  );
  const [preview, setPreview] = useState<{
    body: Correction;
    key: string;
  } | null>(null);
  const [error, setError] = useState("");
  const adjust = useMutation({
    mutationFn: (body: Correction) => correctCharges(body, ctx.options),
    onSuccess: async (result, body) => {
      if (result.applied) {
        setPreview(null);
        await refresh();
      } else setPreview({ body, key: result.confirm });
    },
  });
  const clear = () => {
    setPreview(null);
    adjust.reset();
    setError("");
  };
  return (
    <>
      {entry && entry.revision > 1 && <Adjustments entry={entry} />}
      <form
        className="cost-edit"
        onSubmit={(e) => {
          e.preventDefault();
          const fields = new FormData(e.currentTarget);
          if (preview) {
            adjust.mutate({ ...preview.body, confirm: preview.key });
            return;
          }
          try {
            setError("");
            const entries = entry
              ? [
                  {
                    call_id: entry.id,
                    revision: entry.revision,
                    ...(choice === "provider_evidence"
                      ? {
                          usd: String(fields.get("amount")),
                          reference: entry.reference,
                        }
                      : {}),
                  },
                ]
              : selection
                ? selection.map((x) => ({
                    call_id: x.id,
                    revision: x.revision,
                  }))
                : csv(String(fields.get("lines")));
            if (!entries.length) throw new Error("Add at least one call.");
            adjust.mutate({ reason: choice, entries });
          } catch (e) {
            setError((e as Error).message);
          }
        }}
      >
        {!selection && entry && (
          <Field label="Correct charge">
            {(props) => (
              <Select
                {...props}
                disabled={adjust.isPending}
                value={choice}
                onChange={(e) => {
                  clear();
                  setChoice(e.target.value as Correction["reason"]);
                }}
              >
                <option value="provider_evidence">Enter provider charge</option>
                <option value="confirmed_no_charge">Confirm no charge</option>
                <option value="apply_private_rates">Apply private rates</option>
              </Select>
            )}
          </Field>
        )}
        {entry && choice === "provider_evidence" && (
          <Field label="Confirmed charge in USD">
            {(props) => (
              <Input
                {...props}
                name="amount"
                required
                inputMode="decimal"
                pattern={pattern}
                disabled={adjust.isPending}
                onChange={clear}
              />
            )}
          </Field>
        )}
        {!entry && !selection && (
          <Field
            label="Paste provider evidence as CSV"
            hint="Match the exact recorded generation reference. Up to 250 rows. Do not include credentials."
          >
            {(props) => (
              <Textarea
                {...props}
                required
                rows={4}
                name="lines"
                placeholder="call_id,revision,reference,usd"
                onChange={clear}
                disabled={adjust.isPending}
              />
            )}
          </Field>
        )}
        {selection && (
          <b>Reprice {selection.length} selected calls using private rates</b>
        )}
        <Warning error={adjust.error} />
        {error && <p role="alert">{error}</p>}
        {preview && adjust.data && (
          <div className="cost-preview">
            <b>
              {adjust.data.calls.length} calls · Change {usd(adjust.data.delta)}
            </b>
            {adjust.data.calls.map((call) => (
              <p key={call.id}>
                {call.id.slice(0, 8)} · {usd(call.previous)} →{" "}
                {usd(call.updated)} · {label(call.state)}
                {Number(call.released) > 0
                  ? " · Release " + usd(call.released)
                  : ""}
              </p>
            ))}
            <small>
              Confirmation records an adjustment in the original period. The
              previous charge remains in history.
            </small>
          </div>
        )}
        {adjust.data?.applied && (
          <small role="status">Adjustment recorded.</small>
        )}
        <div className="actions">
          {preview && (
            <Button type="button" onClick={clear}>
              Cancel
            </Button>
          )}
          <Button
            variant={preview ? "primary" : "secondary"}
            disabled={adjust.isPending}
          >
            {preview ? "Confirm correction" : "Preview changes"}
          </Button>
        </div>
      </form>
    </>
  );
}

export function Statements({
  ctx,
  controls,
}: {
  ctx: Scope;
  controls: CostControls;
}) {
  const refresh = useRefreshCosts();
  const query = useGetCostStatements();
  const [provider, setProvider] = useState("");
  const create = useMutation({
    mutationFn: (body: Statement) => addCostStatement(body, ctx.options),
    onSuccess: () => refresh(),
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteCostStatement(id, ctx.options),
  });
  const yesterday = calendar(Date.now() / 1000 - 86400);
  return (
    <>
      <section className="account-panel">
        <h2>Compare a provider statement</h2>
        <small>
          Use full UTC days and the same provider account as the statement. A
          difference stays unallocated and can include activity outside AI
          Gateway.
        </small>
        <form
          className="cost-fields"
          onSubmit={(e) => {
            e.preventDefault();
            const form = new FormData(e.currentTarget);
            create.mutate({
              provider: String(form.get("provider")),
              connection_id: String(form.get("connection")) || null,
              start: seconds(String(form.get("start"))),
              end: seconds(String(form.get("end"))) + 86400,
              usd: String(form.get("amount")),
            });
          }}
        >
          <Field label="Provider">
            {(props) => (
              <Select
                {...props}
                name="provider"
                required
                value={provider}
                onChange={(e) => setProvider(e.target.value)}
              >
                <option value="" disabled>
                  Choose provider
                </option>
                {Object.entries(controls.subjects.provider).map(
                  ([id, text]) => (
                    <option key={id} value={id}>
                      {text}
                    </option>
                  ),
                )}
              </Select>
            )}
          </Field>
          <Field label="Provider account">
            {(props) => (
              <Select
                {...props}
                name="connection"
                key={provider}
                disabled={!provider}
              >
                <option value="">All accounts</option>
                {Object.entries(controls.subjects.connection ?? {})
                  .filter(
                    ([id]) => controls.subjects.service?.[id] === provider,
                  )
                  .map(([id, text]) => (
                    <option key={id} value={id}>
                      {text}
                    </option>
                  ))}
              </Select>
            )}
          </Field>
          {["start", "end"].map((key) => (
            <Field key={key} label={key === "start" ? "From" : "Through"}>
              {(props) => (
                <Input
                  {...props}
                  name={key}
                  type="date"
                  required
                  max={yesterday}
                  defaultValue={yesterday}
                />
              )}
            </Field>
          ))}
          <Field label="Statement total (USD)">
            {(props) => (
              <Input
                {...props}
                name="amount"
                inputMode="decimal"
                pattern={pattern}
                required
                placeholder="0.00"
              />
            )}
          </Field>
          <Button variant="primary" disabled={create.isPending}>
            Compare
          </Button>
        </form>
        <Warning error={create.error ?? query.error} />
        <Table
          label="statements"
          compact
          rows={query.data ?? []}
          rowId={(r) => r.id}
          empty="No comparisons saved."
          columns={[
            {
              label: "Provider",
              value: (r) => r.provider,
              render: (r) => (
                <>
                  {r.provider}
                  <small>
                    {r.connection_id
                      ? (controls.subjects.connection[r.connection_id] ??
                        "Deleted account")
                      : "All accounts"}
                  </small>
                </>
              ),
            },
            {
              label: "UTC dates",
              value: (r) => r.start,
              render: (r) => (
                <>
                  {calendar(r.start)} – {calendar(r.end - 1)}
                  {r.incomplete && <small>Incomplete history</small>}
                </>
              ),
            },
            {
              label: "Statement",
              value: (r) => Number(r.usd),
              render: (r) => usd(r.usd),
            },
            {
              label: "Known",
              value: (r) => Number(r.known),
              render: (r) => usd(r.known),
            },
            {
              label: "Difference",
              value: (r) => Number(r.difference),
              render: (r) => usd(r.difference),
            },
            { label: "Unresolved", value: (r) => r.unresolved },
            {
              label: "Actions",
              rowAction: true,
              render: (r) => (
                <Confirm
                  title="Delete comparison"
                  label="Delete"
                  compact
                  busy={remove.isPending}
                  action={async () => {
                    try {
                      await remove.mutateAsync(r.id);
                      await refresh();
                      return undefined;
                    } catch (e) {
                      return (e as Error).message;
                    }
                  }}
                >
                  Recorded provider calls are unaffected.
                </Confirm>
              ),
            },
          ]}
        />
      </section>
      <section className="account-panel">
        <h2>Reconcile individual generations</h2>
        <small>
          Export provider calls and match the ID and revision from AI Gateway to
          the generation reference on your provider statement.
        </small>
        <Corrections ctx={ctx} />
      </section>
    </>
  );
}
