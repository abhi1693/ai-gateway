"use client";

import { canManage } from "@/features/workspace/context";
import { DetailList } from "@/ui/organisms/detail";
import type { CallCost } from "@/lib/api/generated";
import { Link } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import { modelKey } from "@/lib/model-link";
import { traceLink } from "@/features/monitoring/links";
import { date, label, number } from "@/features/monitoring/format";
import { usd, type Scope, costLink } from "./shared";
import { Corrections } from "./corrections";

export function Receipt({
  ctx,
  entry,
}: Readonly<{ ctx: Scope; entry: CallCost }>) {
  const scoped = "owner" in ctx.data;
  const role = ctx.account.account.role;
  const current =
    "owner" in ctx.data && entry.connection_id
      ? Object.entries(ctx.data.connection_ids ?? {}).find(
          ([, id]) => id === entry.connection_id,
        )?.[0]
      : null;
  return (
    <section className="account-panel cost-receipt">
      <div className="cost-heading">
        <h2>Call breakdown</h2>
        {canManage(role) && current && entry.channel !== "subscription" && (
          <Link href={"/models/" + modelKey(current, entry.model) + "/edit"}>
            Edit rates
          </Link>
        )}
        {role !== "billing" && entry.source !== "socket" && (
          <Link
            href={traceLink(entry.trace_id, {
              mode: entry.benchmark ? "evaluation" : "live",
              workspace_id: scoped ? undefined : entry.owner,
            })}
          >
            Open log
          </Link>
        )}
        <Link
          href={costLink(
            {
              period: "custom",
              start: Math.floor(entry.created / 86400) * 86400 - 86400,
              end: Math.floor(entry.created / 86400) * 86400 + 172800,
              trace_id: entry.trace_id,
              group: "role",
            },
            "summary",
            scoped,
          )}
        >
          Request total
        </Link>
      </div>
      <DetailList
        className="cost-facts"
        items={[
          ["Model", entry.model],
          ["Reported model", entry.reported_model],
          ["Account", entry.connection],
          ["Model creator", entry.creator],
          ["Upstream host", entry.host],
          ["Registry revision", entry.catalog],
          [
            "Local allocation",
            entry.internal_usd != null ? usd(entry.internal_usd) : null,
          ],
          ["Source", entry.source],
          ["Call ID", entry.id],
          ["Provider reference", entry.reference],
          ["Pricing", entry.basis],
          ["Charge", entry.usd == null ? label(entry.state) : usd(entry.usd)],
          ["Reserved", usd(entry.reserved)],
          ["Admission quote", usd(entry.quote)],
          ["Alias", entry.alias],
          ["Version", entry.version],
          ["Alias path", entry.alias_path?.join(" → ")],
          ["API token ID", entry.token_id],
          [
            "Usage",
            entry.tokens != null ? number(entry.tokens) + " tokens" : null,
          ],
        ]}
        omitEmpty
      />
      {entry.reason && <p className="cost-note">{entry.reason}</p>}
      {entry.lines.length > 0 && (
        <Table
          compact
          label="price components"
          rows={entry.lines}
          columns={[
            { label: "Component", value: (r) => label(r.item) },
            { label: "Quantity", value: (r) => r.quantity + " " + r.unit },
            {
              label: "Rate",
              value: (r) => {
                function unitSuffix() {
                  if (r.unit === "token" || r.unit === "character")
                    return " / 1M";
                  return r.unit === "search" ? " / 1K" : " / unit";
                }
                return usd(r.rate) + unitSuffix();
              },
            },
            {
              label: "Source",
              value: (r) => r.source,
              render: (r) => (
                <>
                  {r.source}
                  {r.checked && <small>{date(r.checked)}</small>}
                </>
              ),
            },
            {
              label: "Amount",
              value: (r) => Number(r.usd),
              render: (r) => usd(r.usd),
            },
          ]}
          empty="No price components."
        />
      )}
      {scoped &&
        canManage(role) &&
        entry.channel === "api" &&
        entry.state !== "pending" && (
          <Corrections
            key={entry.id + entry.revision}
            ctx={ctx}
            entry={entry}
          />
        )}
    </section>
  );
}
