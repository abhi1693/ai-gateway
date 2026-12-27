"use client";

import { useEffect } from "react";
import { Workspace } from "@/features/workspace/workspace";
import { hasProvider } from "@/features/workspace/setup-progress";
import { Setup } from "@/features/workspace/setup";
import { canManage } from "@/features/workspace/context";
import { replacePage } from "@/lib/navigation";

function Finish() {
  useEffect(() => replacePage("/overview"), []);
  return null;
}
export default function WorkspaceSetup() {
  return (
    <Workspace title="Overview" page="Workspace setup" standalone pollWorkspace>
      {(ctx) =>
        canManage(ctx.data.role) &&
        !ctx.data.answered &&
        !hasProvider(ctx.data) ? (
          <Setup ctx={ctx} />
        ) : (
          <Finish />
        )
      }
    </Workspace>
  );
}
