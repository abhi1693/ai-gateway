"use client";

import { canManage } from "@/features/workspace/context";
import { fieldText } from "@/lib/field-value";
import { confirmed } from "@/ui/feedback";

import { AmountField } from "@/features/costs/amount-field";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  addCostStatement,
  deleteCostStatement,
  useGetCostStatements,
  type CostControls,
  type Statement,
} from "@/lib/api/generated";
import { Form, Button, Input } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Confirm } from "@/ui/organisms/confirm";
import { Field } from "@/ui/molecules/fields";
import { Table } from "@/ui/organisms/table";
import { calendar, seconds, usd, useRefreshCosts, type Scope } from "./shared";
import { Warning } from "./warning";
import { Corrections } from "./corrections";

export function Statements({
  ctx,
  controls,
}: Readonly<{
  ctx: Scope;
  controls: CostControls;
}>) {
  const editable = canManage(ctx.account.account.role);
  const refresh = useRefreshCosts();
  const query = useGetCostStatements();
  const [provider, setProvider] = useState("");
  const create = useMutation({
    mutationFn: (body: Statement) => addCostStatement(body, ctx.options),
    onSuccess: () => {
      confirmed("Statement added.");
      return refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteCostStatement(id, ctx.options),
  });
  const yesterday = calendar(Date.now() / 1000 - 86400);
  return (
    <>
      <section className="account-panel">
        <h2>
          {editable ? "Compare a provider statement" : "Provider statements"}
        </h2>
        {editable && (
          <>
            <small>
              Use full UTC days and the same provider account as the statement.
              A difference stays unallocated and can include activity outside AI
              Gateway.
            </small>
            <Form
              className="cost-fields"
              onSubmit={(form) => {
                create.mutate({
                  provider: fieldText(form.get("provider")),
                  connection_id: fieldText(form.get("connection")) || null,
                  start: seconds(fieldText(form.get("start"))),
                  end: seconds(fieldText(form.get("end"))) + 86400,
                  usd: fieldText(form.get("amount")),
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
              <AmountField label="Statement total (USD)" placeholder="0.00" />
              <Button
                type="submit"
                variant="primary"
                disabled={create.isPending}
              >
                Compare
              </Button>
            </Form>
          </>
        )}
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
            ...(editable
              ? [
                  {
                    label: "Actions",
                    rowAction: true,
                    render: (r: NonNullable<typeof query.data>[number]) => (
                      <Confirm
                        title="Delete comparison"
                        label="Delete"
                        compact
                        busy={remove.isPending}
                        action={async () => {
                          try {
                            await remove.mutateAsync(r.id);
                            confirmed("Statement deleted.");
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
                ]
              : []),
          ]}
        />
      </section>
      {editable && (
        <section className="account-panel">
          <h2>Reconcile individual generations</h2>
          <small>
            Export provider calls and match the ID and revision from AI Gateway
            to the generation reference on your provider statement.
          </small>
          <Corrections ctx={ctx} />
        </section>
      )}
    </>
  );
}
