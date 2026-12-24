"use client";

import { Link } from "@/ui/atoms";
import { JobError } from "@/components/jobs/job-error";

export function CannotOpen({ error }: Readonly<{ error: unknown }>) {
  return (
    <>
      <h1>Playground</h1>
      <JobError error={error} />
      <Link href="/playground" variant="secondary">
        New chat
      </Link>
    </>
  );
}
