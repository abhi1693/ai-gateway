import type { WorkspaceJobStatus } from "@/lib/api/generated";
import { label } from "@/components/monitoring/format";
import { pending } from "./shared";

export function JobStatus({
  status,
}: Readonly<{ status: WorkspaceJobStatus }>) {
  let color;
  if (pending(status)) color = "pending";
  else if (status === "succeeded") color = "completed";
  else if (status === "expired" || status === "cancelled") color = "cancelled";
  else color = "failed";
  return <span className={"job-status job-" + color}>{label(status)}</span>;
}
