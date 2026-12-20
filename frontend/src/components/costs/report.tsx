"use client";
import { useState } from "react";
import { ArrowRight, Download, X } from "lucide-react";
import { Button, Icon, Input, Select } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import { UsageChart } from "@/ui/organisms/usage-chart";
import { workspaceFetch } from "@/lib/api/request";
import {
  getExportAccountCostsUrl,
  getExportWorkspaceCostsUrl,
  GetAccountCostsPeriod,
  type CostReport,
  type Spend,
  type SpendingGroup,
} from "@/lib/api/generated";
import { number, ms, Updated } from "../monitoring/shared";
import { Statements } from "./reconcile";
import { Calls } from "./calls";
import {
  usd,
  calendar,
  seconds,
  known,
  dimensions,
  fieldFor,
  params,
  useControls,
  useCosts,
  Warning,
  type Group,
  type Scope,
  type Section,
  type Filters,
} from "./shared";

const windows: Record<GetAccountCostsPeriod, string> = {
  month: "Month to date",
  today: "Today",
  "7d": "Last 7 days",
  "30d": "Last 30 days",
  custom: "Custom dates",
};
const sections = {
  summary: "Breakdown",
  calls: "Provider calls",
  statements: "Reconcile",
};
const fieldNames = Object.fromEntries(
  Object.entries(dimensions).map(([k, v]) => [fieldFor(k as Group), v]),
);
const exact = {
  trace_id: "Trace",
  job_id: "Job",
  chat_id: "Conversation",
  turn_id: "Turn",
};
type Update = (patch: Filters, next?: Section) => void;
function initial(scoped: boolean) {
  const q = new URLSearchParams(location.search);
  const raw = q.get("section") ?? "";
  const section =
    Object.hasOwn(sections, raw) && (!scoped ? raw !== "statements" : true)
      ? (raw as Section)
      : "summary";
  const group = q.get("group") as Group;
  const period = q.get("period") as GetAccountCostsPeriod;
  const f: Filters = {
    group:
      group &&
      Object.hasOwn(dimensions, group) &&
      (group !== "workspace" || !scoped)
        ? group
        : scoped
          ? "provider"
          : "workspace",
    period: "month",
  };
  if (Object.hasOwn(windows, period)) {
    if (period === "custom") {
      const start = Number(q.get("start")),
        end = Number(q.get("end"));
      if (
        Number.isInteger(start) &&
        start >= 0 &&
        end > start &&
        end <= 1e11 &&
        Number.isInteger(end)
      )
        Object.assign(f, { period, start, end });
    } else f.period = period;
  }
  for (const key of [...Object.keys(fieldNames), ...Object.keys(exact)]) {
    const value = q.get(key);
    if (!value || value.length > 256 || (scoped && key === "workspace_id"))
      continue;
    if (key === "traffic" && !["all", "live", "evaluation"].includes(value))
      continue;
    if (
      ["workspace_id", "trace_id", "job_id"].includes(key) &&
      !/^[a-f0-9]{32}$/.test(value)
    )
      continue;
    Object.assign(f, { [key]: value });
  }
  return { f, section };
}
function Toolbar({
  ctx,
  f,
  update,
}: {
  ctx: Scope;
  f: Filters;
  update: Update;
}) {
  const scoped = "owner" in ctx.data;
  const [exporting, busy] = useState(false);
  const [failure, fail] = useState<unknown>();
  async function download() {
    fail(null);
    busy(true);
    try {
      const url = (
        scoped ? getExportWorkspaceCostsUrl : getExportAccountCostsUrl
      )(f);
      const r = await workspaceFetch(url);
      if (!r.ok) throw new Error((await r.json()).detail ?? "Export failed.");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await r.blob());
      a.download = "gateway-costs.csv";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch (e) {
      fail(e);
    } finally {
      busy(false);
    }
  }
  return (
    <>
      <div className="cost-toolbar">
        {!scoped && (
          <Select
            aria-label="Workspace"
            value={f.workspace_id ?? ""}
            onChange={(e) =>
              update({ workspace_id: e.target.value || undefined })
            }
          >
            <option value="">All workspaces</option>
            {ctx.account.workspaces.map((w) => (
              <option key={w.id} value={w.id}>
                {w.name}
              </option>
            ))}
          </Select>
        )}
        <Select
          aria-label="Cost period"
          value={f.period}
          onChange={(e) => {
            const period = e.target.value as GetAccountCostsPeriod;
            const today = seconds(calendar(Date.now() / 1000));
            update({
              period,
              start: period === "custom" ? today - 6 * 86400 : undefined,
              end: period === "custom" ? today + 86400 : undefined,
            });
          }}
        >
          {Object.entries(windows).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </Select>
        {f.period === "custom" && f.end != null && f.start != null && (
          <>
            <Input
              type="date"
              aria-label="From UTC"
              value={calendar(f.start)}
              max={calendar(f.end - 1)}
              onChange={(e) => {
                if (e.target.value) update({ start: seconds(e.target.value) });
              }}
            />
            <span>–</span>
            <Input
              type="date"
              aria-label="Through UTC"
              min={calendar(f.start)}
              value={calendar(f.end - 1)}
              onChange={(e) => {
                if (e.target.value)
                  update({ end: seconds(e.target.value) + 86400 });
              }}
            />
          </>
        )}
        <small>UTC</small>
        <Select
          aria-label="Cost traffic"
          value={f.traffic ?? "all"}
          onChange={(e) =>
            update({ traffic: e.target.value as Filters["traffic"] })
          }
        >
          <option value="all">All traffic</option>
          <option value="live">Live only</option>
          <option value="evaluation">Evaluations only</option>
        </Select>
        <Button onClick={download} disabled={exporting}>
          <Icon icon={Download} />
          {exporting ? "Exporting…" : "Export calls"}
        </Button>
      </div>
      <Warning error={failure} />
    </>
  );
}
function Headline({ s, update }: { s: Spend; update: Update }) {
  return (
    <div className="cost-headline">
      <dl>
        <div>
          <dt>Known API spend</dt>
          <dd>{known(s)}</dd>
        </div>
        <div>
          <dt>Provider reported</dt>
          <dd>{usd(s.reported)}</dd>
        </div>
        <div>
          <dt>Estimated</dt>
          <dd>{usd(s.estimated)}</dd>
        </div>
        <div>
          <dt>Reserved</dt>
          <dd>{usd(s.reserved)}</dd>
        </div>
        <div>
          <dt>Fully priced</dt>
          <dd>
            {s.metered ? number(s.priced) + " / " + number(s.metered) : "—"}
          </dd>
        </div>
      </dl>
      <div className="cost-meta">
        <span>{number(s.calls)} provider calls</span>
        {!!s.subscription && (
          <span>
            {number(s.subscription)} subscription ·{" "}
            {number(s.subscription_tokens)} tokens
          </span>
        )}
        {!!s.local && (
          <span>
            {number(s.local)} local · {number(s.local_tokens)} tokens
          </span>
        )}
        {s.internal != null && (
          <span>
            Local allocation {usd(s.internal)} · {s.internal_samples} of{" "}
            {s.local} calls
          </span>
        )}
        {s.pending > 0 && <span>{number(s.pending)} pending</span>}
        {s.unresolved > 0 && (
          <Button
            variant="quiet"
            className="cost-action"
            onClick={() => update({ state: "unresolved" }, "calls")}
          >
            Review {s.unresolved} unresolved <Icon icon={ArrowRight} />
          </Button>
        )}
      </div>
    </div>
  );
}
function Efficiency({ s }: { s: Spend }) {
  return (
    <details className="account-panel cost-efficiency">
      <summary>Efficiency and overhead</summary>
      <dl className="cost-facts">
        {[
          ["Per completed request", usd(s.per_completed)],
          ["Per accepted result", usd(s.per_accepted)],
          ["Completed", number(s.completed)],
          ["Accepted / rated", number(s.accepted) + " / " + number(s.rated)],
          ["Mean completion time", ms(s.mean_ms)],
          ["Recovered requests", number(s.recovered)],
          ["Failed calls", usd(s.failed)],
          ["Retries", usd(s.retries)],
          ["Classifier", usd(s.classifiers)],
          ["Evaluator", usd(s.evaluators)],
          ["Evaluations", usd(s.evaluation)],
          ["Estimated prompt cache savings", usd(s.savings)],
        ].map(([key, value]) => (
          <div key={key}>
            <dt>{key}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <small>
        Categories can overlap. Per-result costs require complete API pricing
        across the whole request. Accepted results also require feedback for
        every completed request.
      </small>
    </details>
  );
}

function Breakdown({
  data,
  f,
  update,
  scoped,
}: {
  data: CostReport;
  f: Filters;
  update: Update;
  scoped: boolean;
}) {
  const group = f.group ?? "provider";
  const title = dimensions[group];
  const total = Number(data.current.known);
  const range = (r: SpendingGroup) =>
    r.previous ? Number(r.current.known) - Number(r.previous.known) : null;
  const drill = (r: SpendingGroup) =>
    update({ [fieldFor(group)]: r.id }, "calls");
  return (
    <>
      {data.current.calls > 0 && (
        <section className="account-panel cost-daily">
          <div className="cost-heading">
            <h2>Daily API spend</h2>
            <small>USD · UTC</small>
          </div>
          {total > 0 ? (
            <UsageChart
              name="Daily API spend"
              monetary
              labels={data.days.map((d) =>
                new Date(d.start * 1000).toLocaleDateString(undefined, {
                  month: "short",
                  day: "numeric",
                  timeZone: "UTC",
                }),
              )}
              fullLabels={data.days.map(
                (d) =>
                  calendar(d.start) +
                  " UTC · " +
                  d.calls +
                  " calls · " +
                  d.unresolved +
                  " unresolved",
              )}
              series={[
                {
                  label: "Reported",
                  values: data.days.map((row) => Number(row.reported)),
                },
                {
                  label: "Estimated",
                  values: data.days.map((row) => Number(row.estimated)),
                },
              ]}
              format={usd}
            />
          ) : (
            <p>
              {data.current.unresolved
                ? "No positive charges could be confirmed. Review unresolved calls for missing prices or usage."
                : "No metered spend in this period."}
            </p>
          )}
        </section>
      )}
      <section className="account-panel">
        <div className="cost-heading">
          <h2>Spend by {title.toLowerCase()}</h2>
          <Select
            aria-label="Group costs by"
            value={group}
            onChange={(e) => update({ group: e.target.value as Group })}
          >
            {Object.entries(dimensions)
              .filter(([key]) => !scoped || key !== "workspace")
              .map(([key, text]) => (
                <option key={key} value={key}>
                  {text}
                </option>
              ))}
          </Select>
        </div>
        <Table<SpendingGroup>
          label="spending groups"
          rows={data.groups}
          rowId={(r) => r.id}
          compact
          columns={[
            {
              label: title,
              value: (r) => r.name,
              render: (r) => (
                <>
                  <Button
                    variant="quiet"
                    className="cost-action"
                    onClick={() => drill(r)}
                  >
                    {r.name}
                  </Button>
                  {["connection", "token"].includes(group) &&
                    r.name !== r.id && <small>{r.id.slice(0, 8)}</small>}
                </>
              ),
            },
            { label: "Calls", value: (r) => r.current.calls },
            {
              label: "Priced / API",
              value: (r) => r.current.priced,
              render: (r) =>
                r.current.metered
                  ? r.current.priced + " / " + r.current.metered
                  : "—",
            },
            {
              label: "Reported",
              value: (r) => Number(r.current.reported),
              render: (r) =>
                r.current.metered ? usd(r.current.reported) : "—",
            },
            {
              label: "Estimated",
              value: (r) => Number(r.current.estimated),
              render: (r) =>
                r.current.metered ? usd(r.current.estimated) : "—",
            },
            { label: "Unresolved", value: (r) => r.current.unresolved },
            {
              label: "Known spend",
              value: (r) => Number(r.current.known),
              render: (r) => <b>{known(r.current)}</b>,
            },
            {
              label: "Share",
              value: (r) => Number(r.current.known),
              render: (r) =>
                total
                  ? ((100 * Number(r.current.known)) / total).toFixed(1) + "%"
                  : "—",
            },
            {
              label: "Change",
              value: (r) => range(r) ?? 0,
              render: (r) => (range(r) == null ? "—" : usd(range(r))),
            },
          ]}
          empty="No provider calls match this period and filters."
        />
        <small>
          Change compares known spend with the preceding equal time span. Select
          a row to inspect the calls.
        </small>
      </section>
      <Efficiency s={data.current} />
    </>
  );
}

export function CostView({
  ctx,
  onFilter,
}: {
  ctx: Scope;
  onFilter: (value?: string | null) => void;
}) {
  const scoped = "owner" in ctx.data;
  const [{ f, section }, set] = useState(() => initial(scoped));
  const reporting = section === "summary" || section === "calls";
  const query = useCosts(scoped, f, reporting);
  const controls = useControls(scoped);
  const update: Update = (patch, next = section) => {
    const filters = { ...f, ...patch };
    set({ f: filters, section: next });
    onFilter(filters.workspace_id);
    history.replaceState(null, "", location.pathname + params(filters, next));
  };
  const data = query.data;
  return (
    <div className="cost-view">
      <div className="cost-menu">
        <div role="group" aria-label="Cost sections" className="segments">
          {Object.entries(sections)
            .filter(([key]) => scoped || key !== "statements")
            .map(([key, name]) => (
              <Button
                key={key}
                aria-pressed={key === section}
                onClick={() => update({}, key as Section)}
              >
                {name}
              </Button>
            ))}
        </div>
        {reporting && <Toolbar ctx={ctx} f={f} update={update} />}
      </div>
      {reporting && (
        <>
          <div className="cost-filters">
            {Object.entries({ ...fieldNames, ...exact }).map(([key, value]) => {
              const field = key as keyof Filters;
              if (key === "workspace_id" || key === "traffic" || !f[field])
                return null;
              const text = String(f[field]);
              const names = controls.data?.subjects[key];
              return (
                <Button
                  key={key}
                  onClick={() => update({ [field]: undefined })}
                >
                  {value} ·{" "}
                  {text === "~unattributed"
                    ? "Unattributed"
                    : names && Object.hasOwn(names, text)
                      ? names[text]
                      : text}
                  <Icon icon={X} />
                </Button>
              );
            })}
            <Updated time={query.data?.as_of} />
          </div>
          <Warning error={query.error} />
          {query.isPending && <p>Loading costs…</p>}
          {data?.incomplete && (
            <p className="cost-note">
              Incomplete history. Coverage starts {calendar(data.history_since)}{" "}
              or when recording began. Individual call details are retained for
              35 days.
            </p>
          )}
          {data && <Headline s={data.current} update={update} />}
          {section === "summary" && data && (
            <Breakdown data={data} f={f} scoped={scoped} update={update} />
          )}
          {section === "calls" && (
            <Calls key={params(f)} ctx={ctx} filters={f} />
          )}
        </>
      )}
      {!reporting && <Warning error={controls.error} />}
      {section === "statements" && scoped && controls.data && (
        <Statements ctx={ctx} controls={controls.data} />
      )}
    </div>
  );
}
