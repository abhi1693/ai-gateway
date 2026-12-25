"use client";

import type { WorkspaceProps } from "./context";
import { Shell } from "./shell";

export function Workspace(props: WorkspaceProps) {
  return <Shell {...props} scope="workspace" />;
}
