import type { WorkspaceInfo } from "@/lib/api/generated";
import { Link } from "@/ui/atoms";
import { role, share, targetLabel } from "./graph";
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
      {alias.targets.map((t, i) => (
        <li key={i}>
          <span>{role(alias.strategy, i)}</span>
          {t.alias ? (
            <Link href={"/aliases/" + t.alias}>{targetLabel(t)}</Link>
          ) : (
            <strong>{targetLabel(t)}</strong>
          )}
          <span>
            {[
              t.reasoning_effort,
              t.enabled === false
                ? "Disabled"
                : t.alias && graph[t.alias]?.enabled === false
                  ? "Alias disabled"
                  : rotation(alias.strategy ?? "direct")
                    ? share(alias.targets, t)
                    : alias.weighted_fallbacks && i > 0
                      ? share(alias.targets.slice(1), t)
                      : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </li>
      ))}
    </ol>
  );
}
