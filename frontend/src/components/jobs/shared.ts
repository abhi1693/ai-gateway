import type { WorkspaceJob, WorkspaceJobStatus } from "@/lib/api/generated";
import type { Context } from "@/components/workspace/context";
import { ms } from "@/components/monitoring/format";

export const pending = (status: WorkspaceJobStatus) =>
  status === "queued" || status === "running" || status === "cancelling";

export function elapsed(start: number, end: number) {
  const duration = Math.round(Math.max(0, end - start) * 1000);
  if (duration < 60000) return ms(duration);
  const seconds = Math.floor(duration / 1000);
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes + " min " + (seconds % 60) + " s";
  return Math.floor(minutes / 60) + " h " + (minutes % 60) + " min";
}

export type JobProps = { job: WorkspaceJob; ctx: Context; compact?: boolean };
