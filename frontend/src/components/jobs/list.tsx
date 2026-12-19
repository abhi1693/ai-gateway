"use client";

import { useEffect, useState } from "react";
import { ArrowRight, Plus, RefreshCw } from "lucide-react";
import {
  getListWorkspaceJobsQueryKey,
  useListWorkspaceJobs,
  WorkspaceJobStatus,
  type ListWorkspaceJobsParams,
  type WorkspaceJob,
  type WorkspaceJobsCounts,
} from "@/lib/api/generated";
import { Button, Icon, Link, Select } from "@/ui/atoms";
import { SearchField } from "@/ui/molecules/fields";
import { Pager, Table } from "@/ui/organisms/table";
import { Workspace, type Context } from "../workspace";
import { date, label } from "../monitoring/shared";
import {
  elapsed,
  JobAction,
  JobError,
  JobStatus,
  RestartJob,
  TokenName,
} from "./shared";

type Filter = NonNullable<ListWorkspaceJobsParams["status"]> | "";
const filters: Filter[] = ["", "active", ...Object.values(WorkspaceJobStatus)];
function count(counts: WorkspaceJobsCounts, status: Filter) {
  if (status === "active")
    return (
      (counts.queued ?? 0) + (counts.running ?? 0) + (counts.cancelling ?? 0)
    );
  return status
    ? (counts[status] ?? 0)
    : Object.values(counts).reduce((a, b) => a + b, 0);
}

function JobList({ ctx }: { ctx: Context }) {
  const [status, setStatus] = useState<Filter>("");
  const [token, setToken] = useState("");
  const [search, setSearch] = useState("");
  const [term, setTerm] = useState("");
  const [page, setPage] = useState(0);
  const [limit, setLimit] = useState(10);
  useEffect(() => {
    if (search.trim() === term) return;
    const timer = window.setTimeout(() => {
      setTerm(search.trim());
      setPage(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [search, term]);
  const params = {
    status: status || undefined,
    token_id: token || undefined,
    q: term || undefined,
    page: page + 1,
    limit,
  };
  const query = useListWorkspaceJobs(params, {
    query: {
      queryKey: [...getListWorkspaceJobsQueryKey(params), ctx.data.owner],
      refetchOnWindowFocus: "always",
      refetchInterval: ({ state }) =>
        state.error
          ? false
          : count(state.data?.counts ?? {}, "active")
            ? 3000
            : 15000,
    },
  });
  const data = query.isError ? undefined : query.data;
  const total = count(data?.counts ?? {}, status);
  useEffect(() => {
    if (data && page > 0 && page * limit >= total)
      setPage(Math.max(0, Math.ceil(total / limit) - 1));
  }, [page, total, limit, data]);
  const refresh = () => void query.refetch();
  const tools = (
    <div className="list-tools jobs-tools">
      <SearchField
        label="Search jobs"
        placeholder="Search target, job or trace ID"
        maxLength={320}
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      <Select
        aria-label="Job status"
        value={status}
        onChange={(e) => {
          setStatus(e.target.value as Filter);
          setPage(0);
        }}
      >
        {filters.map((s) => (
          <option key={s} value={s}>
            {s ? label(s) : "All statuses"}
            {data ? " (" + count(data.counts, s) + ")" : ""}
          </option>
        ))}
      </Select>
      <Select
        aria-label="API token"
        value={token}
        onChange={(e) => {
          setToken(e.target.value);
          setPage(0);
        }}
      >
        <option value="">All tokens</option>
        {ctx.data.tokens.map((t) => (
          <option key={t.id} value={t.id}>
            {t.name}
          </option>
        ))}
      </Select>
      <Button type="button" onClick={refresh} disabled={query.isFetching}>
        <Icon icon={RefreshCw} />
        Refresh
      </Button>
      <Link variant="primary" className="add-record" href="/jobs/add">
        <Icon icon={Plus} />
        New job
      </Link>
    </div>
  );
  if (query.isError)
    return (
      <div className="data-table">
        {tools}
        <JobError error={query.error} />
      </div>
    );
  return (
    <Table<WorkspaceJob>
      label="jobs"
      rowId={(job) => job.id}
      rows={data?.items ?? []}
      tools={tools}
      empty={
        !data
          ? "Loading jobs…"
          : status || token || term
            ? "No jobs match these filters."
            : "No jobs yet. Queue a job here or submit one through the API."
      }
      pager={
        data && total > 0 ? (
          <Pager
            pageIndex={page}
            pageSize={limit}
            total={total}
            setPage={setPage}
            setPageSize={(n) => {
              setLimit(n);
              setPage(0);
            }}
          />
        ) : null
      }
      columns={[
        {
          label: "Target",
          render: (j) => (
            <Link href={"/jobs/" + j.id} className="job-target">
              {j.target ?? "Unknown target"}
              <small title={j.id}>{j.id.slice(0, 8)}</small>
            </Link>
          ),
        },
        {
          label: "Status",
          render: (j) => (
            <>
              <JobStatus status={j.status} />
              {j.provider_status != null && (
                <small>Provider HTTP {j.provider_status}</small>
              )}
            </>
          ),
        },
        { label: "API token", render: (j) => <TokenName job={j} /> },
        { label: "Submitted", render: (j) => date(j.created_at) },
        {
          label: "Elapsed",
          render: (j) => elapsed(j.created_at, j.finished_at ?? j.as_of),
        },
        {
          label: "Actions",
          render: (j) => (
            <div className="actions">
              <RestartJob compact job={j} ctx={ctx} />
              {(j.status === "queued" || j.status === "running") && (
                <JobAction compact job={j} ctx={ctx} onChange={refresh} />
              )}
              <Link
                href={"/jobs/" + j.id}
                className="button square"
                aria-label={"Open job " + j.id.slice(0, 8)}
              >
                <Icon icon={ArrowRight} />
              </Link>
            </div>
          ),
        },
      ]}
    />
  );
}
export function Jobs() {
  return (
    <Workspace title="Jobs">
      {(ctx) => <JobList ctx={ctx} key={ctx.data.owner} />}
    </Workspace>
  );
}
