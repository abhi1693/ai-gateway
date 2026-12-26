import type { WorkspaceInfo } from "@/lib/api/generated";
import { Link } from "@/ui/atoms";
import { role, share, targetKey, targetLabel } from "./graph";
import { rotation } from "./strategies";

export function TargetList({
  alias,
  graph,
}: Readonly<{
  alias: WorkspaceInfo["aliases"][string];
  graph: WorkspaceInfo["aliases"];
}>) {
  return (
    <ol className="alias-summary">
      {alias.targets.map((t, i) => {
        function targetStatus() {
          if (t.enabled === false) return "Disabled";
          if (t.alias && graph[t.alias]?.enabled === false)
            return "Alias disabled";
          if (rotation(alias.strategy ?? "direct"))
            return share(alias.targets, t);
          return alias.weighted_fallbacks && i > 0
            ? share(alias.targets.slice(1), t)
            : null;
        }
        return (
          <li key={targetKey(t)}>
            <span>{role(alias.strategy, i)}</span>
            {t.alias ? (
              <Link href={"/aliases/" + t.alias}>{targetLabel(t)}</Link>
            ) : (
              <strong>{targetLabel(t)}</strong>
            )}
            <span>
              {[t.reasoning_effort, targetStatus()].filter(Boolean).join(" · ")}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
