"use client";

import { useEffect, useState } from "react";
import type { WorkspaceJob } from "@/lib/api/generated";
import type { Context } from "@/components/workspace/context";
import { date } from "@/components/monitoring/format";
import { JobOutput } from "./job-output";

export function JobResult({
  job,
  ctx,
}: Readonly<{ job: WorkspaceJob; ctx: Context }>) {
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
      <JobOutput job={job} ctx={ctx} />
    </section>
  );
}
