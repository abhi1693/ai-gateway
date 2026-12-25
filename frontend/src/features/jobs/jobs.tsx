"use client";

import { Workspace } from "@/features/workspace/workspace";
import { JobList } from "./job-list";

export function Jobs() {
  return (
    <Workspace title="Jobs">
      {(ctx) => <JobList ctx={ctx} key={ctx.data.owner} />}
    </Workspace>
  );
}
