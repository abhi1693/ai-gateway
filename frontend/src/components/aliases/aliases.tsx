"use client";

import { recordId, type View } from "@/components/resources/records";
import { Workspace } from "@/components/workspace/workspace";
import { AliasContent } from "./alias-content";

export function Aliases({ view }: Readonly<{ view: View }>) {
  return (
    <Workspace
      title="Aliases"
      page={
        view === "list"
          ? undefined
          : view === "add"
            ? "Add alias"
            : view === "edit"
              ? "Edit alias"
              : () => recordId()
      }
    >
      {(ctx) => <AliasContent ctx={ctx} view={view} />}
    </Workspace>
  );
}
