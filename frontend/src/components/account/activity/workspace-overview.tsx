"use client";

import { Workspace } from "@/components/workspace/workspace";
import { Report } from "./report";

export function WorkspaceOverview() {
  return (
    <Workspace title="Overview">{(ctx) => <Report ctx={ctx} />}</Workspace>
  );
}
