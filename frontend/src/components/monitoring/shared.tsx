import { visit, scopedHref } from "@/lib/navigation";
import { Button, Icon, Input, Label, Link } from "@/ui/atoms";
import { Search } from "lucide-react";
import type { ReactNode } from "react";
import type { Job, ListAccountLogsParams } from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { list, requestLink, traceLink, tracePattern } from "./links";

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
export const rating = (j: Job) =>
  j.accepted == null ? "Unrated" : j.accepted ? "Accepted" : "Rejected";

export function Updated({ time }: { time?: number }) {
  if (!time) return null;
  const stamp = new Date(time * 1000);
  return (
    <small className="monitor-updated" title={date(time)}>
      Updated{" "}
      <time dateTime={stamp.toISOString()}>{stamp.toLocaleTimeString()}</time>
    </small>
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
export function Lookup({ params }: { params: ListAccountLogsParams }) {
  return (
    <search className="monitor-lookup" aria-label="Find request">
      <form
        action={scopedHref(list)}
        method="get"
        onSubmit={(e) => {
          e.preventDefault();
          const id = String(new FormData(e.currentTarget).get("id"))
            .trim()
            .toLowerCase();
          // An exact ID should find its record even outside the current period.
          visit(
            tracePattern.test(id)
              ? traceLink(id, params)
              : requestLink({
                  request_id: id,
                  workspace_id: params.workspace_id,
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
