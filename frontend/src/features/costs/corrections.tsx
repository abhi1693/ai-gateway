"use client";

import { fieldText } from "@/lib/field-value";
import { confirmed } from "@/ui/feedback";

import { AmountField } from "@/features/costs/amount-field";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  correctCharges,
  type CallCost,
  type Correction,
  type Evidence,
} from "@/lib/api/generated";
import { Form, Button, Textarea } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import { label } from "@/features/monitoring/format";
import { amountPattern, usd, useRefreshCosts, type Scope } from "./shared";
import { Warning } from "./warning";
import { Adjustments } from "./adjustments";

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
      !new RegExp("^" + amountPattern + "$").test(amount) ||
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
}: Readonly<{
  ctx: Scope;
  entry?: CallCost;
  selection?: CallCost[];
}>) {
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
        confirmed("Cost correction applied.");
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
      <Form
        className="cost-edit"
        onSubmit={(fields) => {
          if (preview) {
            adjust.mutate({ ...preview.body, confirm: preview.key });
            return;
          }
          try {
            setError("");
            let entries;
            if (entry)
              entries = [
                {
                  call_id: entry.id,
                  revision: entry.revision,
                  ...(choice === "provider_evidence"
                    ? {
                        usd: fieldText(fields.get("amount")),
                        reference: entry.reference,
                      }
                    : {}),
                },
              ];
            else if (selection)
              entries = selection.map((x) => ({
                call_id: x.id,
                revision: x.revision,
              }));
            else entries = csv(fieldText(fields.get("lines")));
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
                {entry.state === "unknown" &&
                  entry.success &&
                  entry.channel === "api" &&
                  !Number(entry.reserved) && (
                    <option value="apply_catalog_rates">
                      Apply historical catalog rates
                    </option>
                  )}
                <option value="apply_private_rates">Apply private rates</option>
              </Select>
            )}
          </Field>
        )}
        {entry && choice === "apply_catalog_rates" && (
          <p className="cost-note">
            Uses recorded quantities and a retained catalog from the time of the
            call. The account and workspace revision must still match.
          </p>
        )}
        {entry && choice === "provider_evidence" && (
          <AmountField
            label="Confirmed charge in USD"
            disabled={adjust.isPending}
            onChange={clear}
          />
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
        <div className="actions">
          {preview && (
            <Button type="button" onClick={clear}>
              Cancel
            </Button>
          )}
          <Button
            type="submit"
            variant={preview ? "primary" : "secondary"}
            disabled={adjust.isPending}
          >
            {preview ? "Confirm correction" : "Preview changes"}
          </Button>
        </div>
      </Form>
    </>
  );
}
