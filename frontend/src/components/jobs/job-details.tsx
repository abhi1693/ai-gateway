"use client";

import { Workspace } from "@/components/workspace/workspace";
import { Missing } from "@/components/resources/missing";
import { recordId } from "@/components/resources/records";
import { JobContent } from "./job-content";

export function JobDetails() {
  return (
    <Workspace title="Jobs" page="Job details">
      {(ctx) => {
        const id = recordId();
        return /^[a-f0-9]{32}$/.test(id) ? (
          <JobContent key={ctx.data.owner + id} ctx={ctx} id={id} />
        ) : (
          <Missing href="/jobs" />
        );
      }}
    </Workspace>
  );
}
