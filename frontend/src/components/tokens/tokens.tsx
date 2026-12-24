"use client";

import type { View } from "@/components/resources/records";
import { Workspace } from "@/components/workspace/workspace";
import { TokenContent } from "./token-content";

export function Tokens({ view }: Readonly<{ view: View }>) {
  const pages = {
    list: undefined,
    add: "Add token",
    edit: "Edit token",
    detail: "Token details",
  };
  const descriptions = {
    list: undefined,
    add: "Choose a scope and limits for this application.",
    detail: "Review access, usage and expiration.",
    edit: "Change the permissions and limits for this application.",
  };
  return (
    <Workspace
      title="API tokens"
      pollWorkspace={view === "list" || view === "detail"}
      page={pages[view]}
      description={descriptions[view]}
    >
      {(ctx) => <TokenContent ctx={ctx} view={view} />}
    </Workspace>
  );
}
