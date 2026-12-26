import type {
  WorkspaceJob,
  WorkspaceJobs,
  SubmittedJob,
} from "@/lib/api/generated";

export function jobs(
  items: WorkspaceJob[],
  counts?: WorkspaceJobs["counts"],
): WorkspaceJobs {
  if (counts) return { items, counts };
  const totals: WorkspaceJobs["counts"] = {};
  for (const row of items) totals[row.status] = (totals[row.status] ?? 0) + 1;
  return { items, counts: totals };
}

export const child: SubmittedJob = { id: "c".repeat(32) };
export const providerFailure: WorkspaceJob["provider_error"] = {
  code: "invalid_value",
  param: "temperature",
  request_id: "request-at-origin",
};
