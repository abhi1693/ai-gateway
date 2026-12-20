import { visit } from "@/lib/navigation";
import { useRef, useState } from "react";
import { CircleStop, RotateCcw } from "lucide-react";
import type {
  TokenInfo,
  WorkspaceJob,
  WorkspaceJobStatus,
} from "@/lib/api/generated";
import {
  useRestartWorkspaceJob,
  useCancelWorkspaceJob,
  useEraseWorkspaceJobResult,
} from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { Icon, Label, Link, Select } from "@/ui/atoms";
import { Confirm } from "@/ui/organisms/confirm";
import { tokenState } from "../token-state";
import type { Context } from "../workspace";
import { label, ms } from "../monitoring/shared";

export function newKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}

export function jobTokens(tokens: TokenInfo[]) {
  const now = Math.floor(Date.now() / 1000);
  const status = tokens.map((t) => tokenState(t, now));
  const available = tokens.filter(
    (_, i) => status[i] === "Active" || status[i] === "Awaiting usage",
  );
  return { available, status };
}

export const pending = (status: WorkspaceJobStatus) =>
  status === "queued" || status === "running" || status === "cancelling";

export function JobStatus({ status }: { status: WorkspaceJobStatus }) {
  const color = pending(status)
    ? "pending"
    : status === "succeeded"
      ? "completed"
      : status === "expired" || status === "cancelled"
        ? "cancelled"
        : "failed";
  return <span className={"job-status job-" + color}>{label(status)}</span>;
}

export function elapsed(start: number, end: number) {
  const duration = Math.round(Math.max(0, end - start) * 1000);
  if (duration < 60000) return ms(duration);
  const seconds = Math.floor(duration / 1000);
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes + " min " + (seconds % 60) + " s";
  return Math.floor(minutes / 60) + " h " + (minutes % 60) + " min";
}

export function TokenName({ job }: { job: WorkspaceJob }) {
  return job.token_name === null ? (
    <span title={job.token_id}>Revoked · {job.token_id.slice(0, 8)}</span>
  ) : (
    <Link href={"/tokens/" + job.token_id}>{job.token_name}</Link>
  );
}

export function problem(error: unknown) {
  return error instanceof ApiError
    ? error.message
    : "Could not reach AI Gateway. Try again.";
}

export function JobError({ error }: { error: unknown }) {
  return (
    <p role="alert">
      {error instanceof ApiError && error.status === 401 ? (
        <Link href="/">Session expired. Sign in again</Link>
      ) : (
        problem(error)
      )}
    </p>
  );
}

type JobProps = { job: WorkspaceJob; ctx: Context; compact?: boolean };

export function RestartJob(props: JobProps) {
  const { job, compact } = props;
  if (pending(job.status)) return null;
  if (!job.input_available) {
    const label = "Restart job " + job.id.slice(0, 8) + " with new input";
    return (
      <Link
        className={compact ? "button square" : "button"}
        href={"/jobs/add?restart=" + job.id}
        aria-label={label}
        title={label}
      >
        <Icon icon={RotateCcw} />
        {!compact && "Restart job"}
      </Link>
    );
  }
  return <RestartDialog key={job.id} {...props} />;
}

function RestartDialog({ job, ctx, compact }: JobProps) {
  const { revision, tokens } = ctx.data;
  const { available } = jobTokens(tokens);
  const original = available.find((t) => t.id === job.token_id);
  const [tokenId, setTokenId] = useState(job.token_id);
  const token = available.find((t) => t.id === tokenId);
  const key = useRef("");
  const restart = useRestartWorkspaceJob({ request: ctx.options });
  const busy = ctx.busy || restart.isPending || restart.isSuccess;
  if (!available.length)
    return (
      <Link
        className={compact ? "button square" : "button"}
        href={tokens.length ? "/tokens" : "/tokens/add"}
        title="An active API token is required to restart this job"
        aria-label="Set up an API token to restart this job"
      >
        <Icon icon={RotateCcw} />
        {!compact && "Set up token to restart"}
      </Link>
    );
  return (
    <Confirm
      compact={compact}
      danger={false}
      icon={<RotateCcw />}
      title={"Restart job " + job.id.slice(0, 8) + "?"}
      label="Restart job"
      busy={busy}
      action={async () => {
        if (!token) return "Choose an active API token.";
        key.current ||= newKey();
        try {
          const child = await restart.mutateAsync({
            jobId: job.id,
            data: {
              revision,
              token_id: token.id,
              idempotency_key: key.current,
            },
          });
          visit("/jobs/" + child.id);
        } catch (error) {
          return problem(error);
        }
      }}
    >
      Run <strong>{job.target ?? job.id}</strong> again with the saved input and
      current routing rules? The original job stays in your history. Provider
      charges may apply.
      {available.length === 1 && token ? (
        <>
          {" "}
          This job will use <strong>{token.name}</strong>.
        </>
      ) : (
        <Label className="job-restart-token">
          {original
            ? "API token"
            : "The original token is unavailable. Choose an API token."}
          <Select
            value={token?.id ?? ""}
            disabled={busy}
            onChange={(e) => {
              key.current = "";
              setTokenId(e.target.value);
            }}
          >
            <option value="" disabled>
              Choose a token
            </option>
            {available.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name} · {t.id.slice(0, 8)}
              </option>
            ))}
          </Select>
        </Label>
      )}
    </Confirm>
  );
}

export function JobAction({
  job,
  ctx,
  onChange,
  compact = false,
}: JobProps & {
  onChange: (item: WorkspaceJob) => void;
}) {
  const cancel = useCancelWorkspaceJob({ request: ctx.options });
  const erase = useEraseWorkspaceJobResult({ request: ctx.options });
  const finished = job.status === "succeeded";
  if (
    job.status !== "running" &&
    job.status !== "queued" &&
    (!finished || compact)
  )
    return null;
  const action = finished ? "Erase result" : "Cancel job";
  return (
    <Confirm
      key={action + job.id}
      compact={compact}
      label={action}
      title={action + (finished ? " for " : " ") + job.id.slice(0, 8) + "?"}
      dismiss={finished ? "Keep result" : "Keep job"}
      icon={finished ? undefined : <CircleStop />}
      busy={ctx.busy || cancel.isPending || erase.isPending}
      action={async () => {
        try {
          const updated = await (finished ? erase : cancel).mutateAsync({
            jobId: job.id,
          });
          onChange(updated);
        } catch (error) {
          return problem(error);
        }
      }}
    >
      {finished ? (
        "This permanently removes the saved response for everyone in this workspace, including the submitting client. Job history stays visible." +
        (job.input_available
          ? " The encrypted request remains available for restart until the history expires."
          : "")
      ) : (
        <>
          Stop the job for <strong>{job.target ?? job.id}</strong>? Work already
          sent to the provider may still incur charges.
        </>
      )}
    </Confirm>
  );
}
