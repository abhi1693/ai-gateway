import { confirmed } from "@/components/notifications";
import { CircleStop } from "lucide-react";
import {
  type WorkspaceJob,
  useCancelWorkspaceJob,
  useEraseWorkspaceJobResult,
} from "@/lib/api/generated";
import { Confirm } from "@/ui/organisms/confirm";
import { problem } from "@/components/inference";
import type { JobProps } from "./shared";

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
  const restartNote = job.input_available
    ? " The encrypted request remains available for restart until the history expires."
    : "";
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
          if (finished) confirmed("Job result erased.");
          else if (updated.status === "cancelled") confirmed("Job cancelled.");
          else if (updated.status === "cancelling")
            confirmed("Job cancellation requested.");
        } catch (error) {
          return problem(error);
        }
      }}
    >
      {finished ? (
        "This permanently removes the saved response for everyone in this workspace, including the submitting client. Job history stays visible." +
        restartNote
      ) : (
        <>
          Stop the job for <strong>{job.target ?? job.id}</strong>? Work already
          sent to the provider may still incur charges.
        </>
      )}
    </Confirm>
  );
}
