import type { WorkspaceJobStatus } from "@/lib/api/generated";
import { label } from "@/components/monitoring/format";
import { pending } from "./shared";

export function JobStatus({
  status,
}: Readonly<{ status: WorkspaceJobStatus }>) {
  const color = pending(status)
    ? "pending"
    : status === "succeeded"
      ? "completed"
      : status === "expired" || status === "cancelled"
        ? "cancelled"
        : "failed";
  return <span className={"job-status job-" + color}>{label(status)}</span>;
}
