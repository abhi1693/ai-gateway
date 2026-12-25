import { confirmed } from "@/ui/feedback";
import { visit } from "@/lib/navigation";
import { useRef, useState } from "react";
import { RotateCcw } from "lucide-react";
import { useRestartWorkspaceJob } from "@/lib/api/generated";
import { Icon, Label, Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Confirm } from "@/ui/organisms/confirm";
import {
  availableTokens,
  newKey,
  problem,
} from "@/features/playground/inference";
import type { JobProps } from "./shared";

export function RestartDialog({ job, ctx, compact }: Readonly<JobProps>) {
  const { revision, tokens } = ctx.data;
  const available = availableTokens(tokens);
  const originalAvailable = available.some((t) => t.id === job.token_id);
  const [batch, setBatch] = useState(Boolean(job.batch));
  const [tokenId, setTokenId] = useState(job.token_id);
  const token = available.find((t) => t.id === tokenId);
  const key = useRef("");
  const restart = useRestartWorkspaceJob({ request: ctx.options });
  const busy = ctx.busy || restart.isPending || restart.isSuccess;
  if (!available.length)
    return (
      <Link
        variant="secondary"
        className={compact ? "square" : undefined}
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
              ...(batch !== Boolean(job.batch) ? { batch } : {}),
              token_id: token.id,
              idempotency_key: key.current,
            },
          });
          visit("/jobs/" + child.id);
          confirmed("Job submitted for restart.");
        } catch (error) {
          return problem(error);
        }
      }}
    >
      Run <strong>{job.target ?? job.id}</strong> again with the saved input and
      current routing rules?
      {available.length === 1 && token ? (
        <>
          {" "}
          This job will use <strong>{token.name}</strong>.
        </>
      ) : (
        <Label className="job-restart-token">
          {originalAvailable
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
      <Label className="job-restart-token">
        Processing
        <Select
          value={batch ? "batch" : "standard"}
          disabled={busy}
          onChange={(e) => {
            key.current = "";
            setBatch(e.target.value === "batch");
          }}
        >
          <option value="standard">Standard</option>
          <option value="batch">OpenAI Batch · up to 24 hours</option>
        </Select>
      </Label>
    </Confirm>
  );
}
