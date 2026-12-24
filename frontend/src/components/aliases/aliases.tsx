"use client";

import { recordId, type View } from "@/components/resources/records";
import { Workspace } from "@/components/workspace/workspace";
import { AliasContent } from "./alias-content";

export function Aliases({ view }: Readonly<{ view: View }>) {
  function sectionTitle() {
    if (view === "list") return undefined;
    if (view === "add") return "Add alias";
    return view === "edit" ? "Edit alias" : () => recordId();
  }
  return (
    <Workspace title="Aliases" page={sectionTitle()}>
      {(ctx) => <AliasContent ctx={ctx} view={view} />}
    </Workspace>
  );
}
