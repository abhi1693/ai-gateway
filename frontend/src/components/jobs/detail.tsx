"use client";

import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, RefreshCw } from "lucide-react";
import {
  getGetWorkspaceJobQueryKey,
  getGetWorkspaceJobResultQueryKey,
  useGetWorkspaceJob,
  useGetWorkspaceJobResult,
  type WorkspaceJob,
} from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { Button, Icon, Link, Select } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import { Workspace, type Context } from "../workspace";
import { Facts, Missing, recordId } from "../resources";
import { traceLink } from "../monitoring/links";
import { date } from "../monitoring/shared";
import {
  elapsed,
  JobAction,
  RestartJob,
  JobError,
  JobStatus,
  pending,
  TokenName,
} from "./shared";

import { Transcript, FollowUp, Files, artifacts } from "./result";
import { lastPrompt, suggestedOutput } from "./attachments";

function Output({ job, ctx }: { job: WorkspaceJob; ctx: Context }) {
  const id = job.id,
    owner = ctx.data.owner;
  const [raw, setRaw] = useState(false);
  const result = useGetWorkspaceJobResult(id, {
    query: {
      queryKey: [...getGetWorkspaceJobResultQueryKey(id), owner],
      gcTime: 0,
      retry: false,
      refetchOnReconnect: false,
      refetchOnWindowFocus: false,
    },
  });
  if (result.isError)
    return (
      <>
        <JobError error={result.error} />
        <Button onClick={() => void result.refetch()}>Try again</Button>
      </>
    );
  if (!result.data) return <p role="status">Loading result…</p>;
  const data = result.data;
  const message = Array.isArray(data.choices) ? data.choices[0]?.message : null;
  const text =
    typeof message?.content === "string" && message.content.trim()
      ? message.content
      : typeof message?.audio?.transcript === "string"
        ? message.audio.transcript
        : "";
  const items = artifacts(id, message);
  const hasAnswer = !!text || items.length > 0;
  const json = raw || !hasAnswer;
  const original = lastPrompt(data.input_messages);
  const automatic = data.requested_output === "auto";
  const missing = automatic && !items.length && suggestedOutput(original);
  const previousExport = ["mp4", "mp3", "wav"].includes(
    String(data.requested_output),
  );
  const opened = (data.web_operations as { openPage?: number } | undefined)
    ?.openPage;
  return (
    <div className="job-result">
      <div className="job-actions">
        {hasAnswer && (
          <Select
            aria-label="Result format"
            value={raw ? "json" : "answer"}
            onChange={(e) => setRaw(e.target.value === "json")}
          >
            <option value="answer">Answer</option>
            <option value="json">Full JSON</option>
          </Select>
        )}
        {typeof data.model === "string" && <small>Model · {data.model}</small>}
        {!!text && !items.length && (
          <small>Text only{automatic ? " · Automatic" : ""}</small>
        )}
        {previousExport && <small>Previous export</small>}
        {typeof data.web_search_calls === "number" && (
          <small>Web searches · {data.web_search_calls}</small>
        )}
        {typeof opened === "number" && <small>Pages opened · {opened}</small>}
        {original && (
          <Link variant="secondary" href={"/jobs/add?from=" + id}>
            Reuse prompt
          </Link>
        )}
      </div>
      {!json && (
        <>
          {missing && (
            <p className="job-suggestion">
              {missing === "video"
                ? "This job returned text. Reuse the prompt and choose a video model to generate an MP4."
                : "Automatic accepted a text answer. Reuse the prompt and select an output format to require a downloadable file."}
            </p>
          )}
          <Transcript messages={data.input_messages} />
          <Files jobId={id} items={items} />
        </>
      )}
      {(json || text) && (
        <CopyField
          key={String(json)}
          label={json ? "Full response" : "Assistant response"}
          multiline
          value={json ? JSON.stringify(data, null, 2) : text}
        />
      )}
      {!json &&
        !previousExport &&
        data.requested_output !== "image" &&
        text &&
        Array.isArray(data.input_messages) && <FollowUp job={job} ctx={ctx} />}
    </div>
  );
}

function Result({ job, ctx }: { job: WorkspaceJob; ctx: Context }) {
  // Stop displaying the answer at expiry even if the next status poll is delayed.
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    if (!job.expires_at) return;
    const timer = window.setTimeout(
      () => setExpired(true),
      Math.max(0, (job.expires_at - job.as_of) * 1000),
    );
    return () => window.clearTimeout(timer);
  }, [job.expires_at, job.as_of]);
  if (expired) return <p>The saved response has expired.</p>;
  return (
    <section className="panel">
      <div className="record-head">
        <div>
          <h2>Result</h2>
          {job.expires_at && (
            <small>Available until {date(job.expires_at)}</small>
          )}
        </div>
      </div>
      <Output job={job} ctx={ctx} />
    </section>
  );
}

function stateDescription(job: WorkspaceJob) {
  switch (job.status) {
    case "queued":
      return (
        "Waiting for capacity. The job must start by " +
        date(job.start_by) +
        "."
      );
    case "running":
      return "The router is processing this request. You can leave this page and return later.";
    case "cancelling":
      return "Cancellation requested. Waiting for the worker to stop.";
    case "cancelled":
      return "This job was cancelled. No response was saved.";
    case "interrupted":
      return "The worker stopped without confirming the outcome. Check the trace and usage before submitting again.";
    case "expired":
      return job.error_code === "job_queue_timeout"
        ? "The job reached its start deadline while waiting in the queue."
        : "The saved response expired or was erased.";
    case "failed":
      if (job.provider_hint) return job.provider_hint;
      if (job.error_code === "codex_image_unavailable")
        return "Codex could not return a usable image. Check image generation access and the output size before retrying.";
      if (job.error_code === "provider_unavailable" && job.http_status === 502)
        return "The provider returned an error. Its original HTTP status was not recorded.";
      return job.error_code === "invalid_api_key" ||
        job.error_code === "workspace_changed"
        ? "Access changed before the job completed. Check the API token and workspace settings."
        : "The job failed. No response was saved.";
    case "succeeded":
      return null;
  }
}

function Details({ ctx, id }: { ctx: Context; id: string }) {
  const client = useQueryClient();
  const query = useGetWorkspaceJob(id, {
    query: {
      queryKey: [...getGetWorkspaceJobQueryKey(id), ctx.data.owner],
      refetchOnWindowFocus: "always",
      refetchInterval: ({ state }) => {
        if (state.error || !state.data) return false;
        return pending(state.data.status)
          ? 2000
          : state.data.status === "succeeded"
            ? 15000
            : false;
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
  const trace = job.trace_id;
  return (
    <div className="job-details">
      <section className="panel">
        <div className="record-head">
          <h2>{job.target ?? "Unknown target"}</h2>
          <div className="job-actions">
            <Button
              type="button"
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              <Icon icon={RefreshCw} />
              Refresh
            </Button>
            <RestartJob job={job} ctx={ctx} />
            <JobAction
              job={job}
              ctx={ctx}
              onChange={(updated) => {
                void client.cancelQueries({ queryKey: query.queryKey });
                client.setQueryData(query.queryKey, updated);
              }}
            />
          </div>
        </div>
        <Facts
          items={[
            ["Status", <JobStatus status={job.status} />],
            ["API token", <TokenName job={job} />],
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
        {summary && (
          <p
            role={
              job.status === "failed" || job.status === "interrupted"
                ? "alert"
                : "status"
            }
            className="job-note"
          >
            {summary}
            {job.error_code && (
              <code>
                {job.provider_status != null &&
                  "Provider HTTP " + job.provider_status + " · "}
                {job.http_status
                  ? "Router HTTP " + job.http_status + " · "
                  : ""}
                {job.error_code}
                {job.provider_error?.code && " · " + job.provider_error.code}
                {job.provider_error?.param && " · " + job.provider_error.param}
              </code>
            )}
          </p>
        )}
      </section>
      {job.status === "succeeded" && <Result job={job} ctx={ctx} />}
      <section className="panel">
        <Facts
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

export function JobDetails() {
  return (
    <Workspace title="Jobs" page="Job details">
      {(ctx) => {
        const id = recordId();
        return /^[a-f0-9]{32}$/.test(id) ? (
          <Details key={ctx.data.owner + id} ctx={ctx} id={id} />
        ) : (
          <Missing href="/jobs" />
        );
      }}
    </Workspace>
  );
}
