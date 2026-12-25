"use client";

import { Workspace } from "@/features/workspace/workspace";
import { LoadPlayground } from "./load-playground";

export function Playground() {
  return (
    <Workspace title="Playground" customHeader>
      {(ctx) => <LoadPlayground ctx={ctx} key={ctx.data.owner} />}
    </Workspace>
  );
}
