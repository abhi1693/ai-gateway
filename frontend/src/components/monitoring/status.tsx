import type { Job } from "@/lib/api/generated";
import { label } from "./format";

export function Status({ job }: Readonly<{ job: Job }>) {
  const text =
    job.outcome === "completed" && job.retries > 0
      ? "Recovered"
      : label(job.outcome);
  return <span className={"job-status job-" + job.outcome}>{text}</span>;
}
