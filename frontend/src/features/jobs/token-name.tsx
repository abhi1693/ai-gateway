import type { WorkspaceJob } from "@/lib/api/generated";
import { Link } from "@/ui/atoms";

export function TokenName({ job }: { job: WorkspaceJob }) {
  return job.token_name === null ? (
    <span title={job.token_id}>Revoked · {job.token_id.slice(0, 8)}</span>
  ) : (
    <Link href={"/tokens/" + job.token_id}>{job.token_name}</Link>
  );
}
