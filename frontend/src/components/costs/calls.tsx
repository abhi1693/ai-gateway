"use client";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  getGetAccountChargesQueryOptions,
  getGetWorkspaceChargesQueryOptions,
  type CallCost,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { Button, Input, Link, Select } from "@/ui/atoms";

import { Table } from "@/ui/organisms/table";
import { modelKey } from "../model-link";
import { traceLink } from "../monitoring/links";
import { date, label, number } from "../monitoring/shared";
import { Warning, usd, type Filters, type Scope, costLink } from "./shared";
import { Corrections } from "./reconcile";

function Receipt({ ctx, entry }: { ctx: Scope; entry: CallCost }) {
  const scoped = "owner" in ctx.data;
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
        {current && entry.channel !== "subscription" && (
          <Link href={"/models/" + modelKey(current, entry.model) + "/edit"}>
            Edit rates
          </Link>
        )}
        {entry.source !== "socket" && (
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
      <dl className="cost-facts">
        {[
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
        ].map(
          ([key, value]) =>
            value && (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ),
        )}
      </dl>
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
              value: (r) =>
                usd(r.rate) +
                (r.unit === "token" || r.unit === "character"
                  ? " / 1M"
                  : r.unit === "search"
                    ? " / 1K"
                    : " / unit"),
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
      {scoped && entry.channel === "api" && entry.state !== "pending" && (
        <Corrections key={entry.id + entry.revision} ctx={ctx} entry={entry} />
      )}
    </section>
  );
}

export function Calls({ ctx, filters }: { ctx: Scope; filters: Filters }) {
  const scoped = "owner" in ctx.data;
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
            <div className="pager">
              <small>Page {page}</small>
              <Button disabled={page <= 1} onClick={() => move(page - 1)}>
                Previous
              </Button>
              <Button disabled={!q.data?.more} onClick={() => move(page + 1)}>
                Next
              </Button>
            </div>
          }
          empty={
            q.isPending ? "Loading charges…" : "No calls match these filters."
          }
          columns={[
            ...(scoped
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
                        <Input
                          type="checkbox"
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
              render: (c) =>
                c.success == null
                  ? "Pending"
                  : c.success
                    ? "Succeeded"
                    : "Failed",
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
                c.source === "socket" ? (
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
        {!!chosen.length && (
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
