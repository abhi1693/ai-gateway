"use client";

import { useEffect, useState } from "react";
import { ArrowRight, MessagesSquare } from "lucide-react";
import { nextPoll, poll } from "@/lib/api/polling";
import {
  getListWorkspaceJobsQueryKey,
  useListWorkspaceJobs,
  WorkspaceJobStatus,
  type ListWorkspaceJobsParams,
  type WorkspaceJob,
  type WorkspaceJobsCounts,
} from "@/lib/api/generated";
import { Link } from "@/ui/atoms";
import { IconLink, Select } from "@/ui/molecules";
import { TableTools } from "@/ui/molecules/table-tools";
import { Pager } from "@/ui/organisms/pager";
import { Table } from "@/ui/organisms/table";
import { canManage, type Context } from "@/features/workspace/context";
import { date, label } from "@/features/monitoring/format";
import { elapsed } from "./shared";
import { JobAction } from "./job-action";
import { JobError } from "./job-error";
import { JobStatus } from "./job-status";
import { RestartJob } from "./restart-job";
import { TokenName } from "./token-name";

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

export function JobList({ ctx }: Readonly<{ ctx: Context }>) {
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
      ...poll(),
      refetchInterval: ({ state }) =>
        nextPoll(
          state.error,
          count(state.data?.counts ?? {}, "active") ? 3000 : 15000,
        ),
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
    <TableTools
      className="jobs-tools"
      search={{
        label: "Search jobs",
        placeholder: "Search target, job or trace ID",
        maxLength: 320,
        value: search,
        onChange: (e) => setSearch(e.target.value),
      }}
      action={{
        href: "/playground",
        icon: MessagesSquare,
        label: "Open Playground",
      }}
    >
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
    </TableTools>
  );
  if (query.isError)
    return (
      <div className="data-table">
        {tools}
        <JobError error={query.error} />
      </div>
    );
  function emptyMessage() {
    if (!data) return "Loading jobs…";
    return status || token || term
      ? "No jobs match these filters."
      : "No background jobs yet. Jobs submitted through the API will appear here.";
  }
  return (
    <Table<WorkspaceJob>
      label="jobs"
      rowId={(job) => job.id}
      rows={data?.items ?? []}
      tools={tools}
      empty={emptyMessage()}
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
              <small title={j.id}>
                {j.id.slice(0, 8)}
                {j.batch && " · Batch"}
              </small>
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
          rowAction: true,
          render: (j) => (
            <div className="actions">
              {canManage(ctx.data.role) && (
                <RestartJob compact job={j} ctx={ctx} />
              )}
              {canManage(ctx.data.role) &&
                (j.status === "queued" || j.status === "running") && (
                  <JobAction compact job={j} ctx={ctx} onChange={refresh} />
                )}
              <IconLink
                href={"/jobs/" + j.id}
                icon={ArrowRight}
                label={"Open job " + j.id.slice(0, 8)}
              />
            </div>
          ),
        },
      ]}
    />
  );
}
