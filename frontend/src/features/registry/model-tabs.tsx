"use client";

import { Link } from "@/ui/atoms";
import { workspaceModelList } from "./catalog";

export function ModelTabs() {
  const privateView = workspaceModelList();
  return (
    <nav aria-label="Model views" className="catalog-tabs">
      <Link href="/models" aria-current={!privateView ? "page" : undefined}>
        Catalog
      </Link>
      <Link
        href="/models?view=workspace"
        aria-current={privateView ? "page" : undefined}
      >
        Workspace models
      </Link>
      <Link href="/providers">Browse providers</Link>
    </nav>
  );
}
