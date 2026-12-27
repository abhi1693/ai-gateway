"use client";

import { ExecutionCost } from "@/features/costs/execution-cost";
import { nextPoll, poll } from "@/lib/api/polling";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight } from "lucide-react";
import {
  getGetWorkspaceJobQueryKey,
  useGetWorkspaceJob,
  type WorkspaceJob,
} from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { Button, Icon, Link } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import { canManage, type Context } from "@/features/workspace/context";
import { DetailList } from "@/ui/organisms/detail";
import { Missing } from "@/features/resources/missing";
import { traceLink } from "@/features/monitoring/links";
import { date } from "@/features/monitoring/format";
import { elapsed, pending } from "./shared";
import { JobAction } from "./job-action";
import { RestartJob } from "./restart-job";
import { JobError } from "./job-error";
import { JobStatus } from "./job-status";
import { TokenName } from "./token-name";
import { JobResult } from "./job-result";

function stateDescription(job: WorkspaceJob) {
  switch (job.status) {
    case "queued":
      return (
        "Waiting for capacity. The job must start by " +
        date(job.start_by) +
        "."
      );
    case "running":
      return "You can leave this page and return later.";
    case "cancelling":
      return "Waiting for the job to stop.";
    case "cancelled":
      return "No response was saved.";
    case "interrupted":
      return "The outcome is unknown. Check the trace and usage before retrying.";
    case "expired":
      return job.error_code === "job_queue_timeout"
        ? "The job reached its start deadline while waiting in the queue."
        : "The saved response expired or was erased.";
    case "failed":
      if (job.provider_hint) return job.provider_hint;
      if (job.error_code === "codex_image_unavailable")
        return "Codex could not return a usable image. Check image generation access and the output size before retrying.";
      if (job.error_code === "provider_unavailable" && job.http_status === 502)
        return "The provider returned an error.";
      return job.error_code === "invalid_api_key" ||
        job.error_code === "workspace_changed"
        ? "Access changed before the job completed. Check the API token and workspace settings."
        : "No response was saved.";
    case "succeeded":
      return null;
  }
}

export function JobContent({
  ctx,
  id,
}: Readonly<{ ctx: Context; id: string }>) {
  const client = useQueryClient();
  const query = useGetWorkspaceJob(id, {
    query: {
      queryKey: [...getGetWorkspaceJobQueryKey(id), ctx.data.owner],
      ...poll(),
      refetchInterval: ({ state }) => {
        if (state.error) return nextPoll(state.error);
        if (!state.data) return false;
        if (pending(state.data.status)) return 2000;
        if (state.data.status === "succeeded") return 15000;
        return false;
      },
    },
  });
  if (query.isError) {
    if (query.error instanceof ApiError && query.error.status === 404)
      return <Missing href="/jobs" />;
    return (
      <>
        <JobError error={query.error} />
        <Button onClick={() => void query.refetch()}>Try again</Button>
      </>
    );
  }
  if (!query.data) return <p>Loading job…</p>;
  const job = query.data;
  const summary = stateDescription(job);
  const failed = job.status === "failed" || job.status === "interrupted";
  const note = summary && (
    <>
      {summary}
      {job.error_code && (
        <code>
          {job.provider_status != null &&
            "Provider HTTP " + job.provider_status + " · "}
          {job.http_status ? "Gateway HTTP " + job.http_status + " · " : ""}
          {job.error_code}
          {job.provider_error?.code && " · " + job.provider_error.code}
          {job.provider_error?.param && " · " + job.provider_error.param}
        </code>
      )}
    </>
  );
  const editable = canManage(ctx.data.role);
  const trace = job.trace_id;
  return (
    <div className="job-details">
      <section className="panel">
        <div className="record-head">
          <h2>{job.target ?? "Unknown target"}</h2>
          <div className="job-actions">
            <ExecutionCost trace={trace} job={job.id} title="Job cost" />
            {editable && (
              <>
                <RestartJob job={job} ctx={ctx} />
                <JobAction
                  job={job}
                  ctx={ctx}
                  onChange={(updated) => {
                    void client.cancelQueries({ queryKey: query.queryKey });
                    client.setQueryData(query.queryKey, updated);
                  }}
                />
              </>
            )}
          </div>
        </div>
        <DetailList
          className="facts"
          items={[
            ["Processing", job.batch ? "OpenAI Batch" : "Standard"],
            ["Status", <JobStatus key="status" status={job.status} />],
            ["API token", <TokenName key="token" job={job} />],
            ["Elapsed", elapsed(job.created_at, job.finished_at ?? job.as_of)],
            [
              "Request trace",
              trace && job.token_name !== null ? (
                <Link
                  href={traceLink(trace)}
                  title={trace}
                  className="job-trace"
                >
                  {trace.slice(0, 8)} <Icon icon={ArrowUpRight} />
                </Link>
              ) : (
                (trace ?? "—")
              ),
            ],
          ]}
        />
        {note &&
          (failed ? (
            <p role="alert" className="job-note">
              {note}
            </p>
          ) : (
            <output className="job-note status-block">{note}</output>
          ))}
      </section>
      {editable && job.status === "succeeded" && (
        <JobResult job={job} ctx={ctx} />
      )}
      <section className="panel">
        <DetailList
          className="facts"
          items={[
            ["Submitted", date(job.created_at)],
            ["Started", job.started_at ? date(job.started_at) : "—"],
            ["Finished", job.finished_at ? date(job.finished_at) : "—"],
            [
              "Time in queue",
              elapsed(
                job.created_at,
                job.started_at ?? job.finished_at ?? job.as_of,
              ),
            ],
          ]}
        />
        <CopyField label="Job ID" value={id} />
        {job.provider_error?.request_id && (
          <CopyField
            label="Provider request ID"
            value={job.provider_error.request_id}
          />
        )}
        {job.restart_of && (
          <small>
            Restarted from{" "}
            <Link href={"/jobs/" + job.restart_of} title={job.restart_of}>
              {job.restart_of.slice(0, 8)}
            </Link>
          </small>
        )}
      </section>
    </div>
  );
}
