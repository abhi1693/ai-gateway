import { Button, Icon, Input, Label, Link, Select } from "@/ui/atoms";
import { RefreshCw, Search } from "lucide-react";
import type { ReactNode } from "react";
import type {
  GetMonitoringParams,
  Job,
  ListExecutionsParams,
} from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import {
  list,
  modes,
  periods,
  requestLink,
  traceLink,
  tracePattern,
} from "./links";

export const number = (value?: number | null) =>
  value == null
    ? "Unknown"
    : value.toLocaleString(undefined, { maximumFractionDigits: 1 });
export const ms = (value?: number | null) =>
  value == null
    ? "Unknown"
    : value >= 1000
      ? (value / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 }) +
        " s"
      : number(value) + " ms";
export const date = (unix: number) =>
  new Date(unix * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "medium",
  });
export const usd = (value: number | null) =>
  value == null
    ? "Unknown"
    : value.toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: 8,
      });
export const label = (s: string) =>
  s.replaceAll("_", " ").replace(/^./, (v) => v.toUpperCase());
export const ratio = (num: number, den: number) =>
  den ? number((100 * num) / den) + "%" : "—";
export const rating = (j: Job) =>
  j.accepted == null ? "Unrated" : j.accepted ? "Accepted" : "Rejected";

export function Scope({ value }: { value: GetMonitoringParams }) {
  return (
    <>
      <Label>
        Period
        <Select name="period" defaultValue={value.period}>
          {Object.entries(periods).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </Select>
      </Label>
      <Label>
        Traffic
        <Select name="mode" defaultValue={value.mode}>
          {Object.entries(modes).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </Select>
      </Label>
    </>
  );
}
export function Refresh({
  time,
  busy,
  refresh,
}: {
  time?: number;
  busy: boolean;
  refresh: () => void;
}) {
  return (
    <div className="monitor-refresh">
      {time && (
        <small>
          As of{" "}
          <time dateTime={new Date(time * 1000).toISOString()}>
            {date(time)}
          </time>
        </small>
      )}
      <Button type="button" onClick={refresh} disabled={busy}>
        <Icon icon={RefreshCw} />
        Refresh
      </Button>
    </div>
  );
}
export function Problem({
  error,
  children,
}: {
  error: unknown;
  children?: ReactNode;
}) {
  if (!error) return null;
  const status = error instanceof ApiError ? error.status : 0;
  return (
    <div role="alert" className="monitor-alert">
      {status === 401 ? (
        <Link href="/">Session expired. Sign in again</Link>
      ) : status === 404 ? (
        "This trace is unavailable in your workspace or outside the 30-day history."
      ) : status === 400 || status === 422 ? (
        "The filters or page have expired. Open the latest requests."
      ) : (
        "Could not refresh monitoring. Displayed results may be out of date."
      )}{" "}
      {children}
    </div>
  );
}
export function Lookup({ params }: { params: ListExecutionsParams }) {
  return (
    <search className="monitor-lookup" aria-label="Find request">
      <form
        action={list}
        method="get"
        onSubmit={(e) => {
          e.preventDefault();
          const id = String(new FormData(e.currentTarget).get("id"))
            .trim()
            .toLowerCase();
          // An exact ID should find its record even outside the current period.
          location.assign(
            tracePattern.test(id)
              ? traceLink(id, params)
              : requestLink({
                  request_id: id,
                  period: "30d",
                  mode: params.mode,
                }),
          );
        }}
      >
        <Label>
          Trace or request ID
          <Input
            required
            autoComplete="off"
            type="search"
            name="id"
            placeholder="Paste an ID"
            title="Use a 32-character trace ID or a 16-character request ID"
            pattern="([a-fA-F0-9]{16}){1,2}"
            maxLength={32}
          />
        </Label>
        <Button type="submit">
          <Icon icon={Search} />
          Find
        </Button>
      </form>
    </search>
  );
}
export function Status({ job }: { job: Job }) {
  const text =
    job.outcome === "completed" && job.retries > 0
      ? "Recovered"
      : label(job.outcome);
  return <span className={"job-status job-" + job.outcome}>{text}</span>;
}
