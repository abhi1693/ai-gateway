"use client";

import { useState, type ReactNode } from "react";
import { Button } from "@/ui/atoms";
import { Panel } from "@/features/workspace/panel";
import { canManage, type Context } from "@/features/workspace/context";
import { AliasEvaluation } from "./alias-evaluation";
import { ReportView } from "./report-view";

const tabs = ["Overview", "Evaluate", "Activity", "Versions"] as const;

export function AliasSections({
  ctx,
  name,
  children,
}: Readonly<{
  ctx: Context;
  name: string;
  children: ReactNode;
}>) {
  const alias = ctx.data.aliases[name];
  const canEvaluate =
    canManage(ctx.data.role) &&
    alias.published !== false &&
    alias.enabled !== false;
  const [selected, setSelected] = useState<(typeof tabs)[number]>("Overview");
  const page = selected === "Evaluate" && !canEvaluate ? "Overview" : selected;
  const renderSection = () => {
    if (page === "Overview") return children;
    return page === "Evaluate" ? (
      <Panel title="Evaluate alias">
        <AliasEvaluation ctx={ctx} name={name} />
      </Panel>
    ) : (
      <ReportView ctx={ctx} name={name} history={page === "Versions"} />
    );
  };
  return (
    <>
      <nav className="alias-sections" aria-label="Alias details">
        {tabs
          .filter((t) => t !== "Evaluate" || canEvaluate)
          .map((t) => (
            <Button
              key={t}
              type="button"
              variant="quiet"
              aria-current={page === t ? "page" : undefined}
              onClick={() => setSelected(t)}
            >
              {t}
            </Button>
          ))}
      </nav>
      {renderSection()}
    </>
  );
}
