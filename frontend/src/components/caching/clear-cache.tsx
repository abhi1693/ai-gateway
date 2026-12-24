import { useQueryClient } from "@tanstack/react-query";
import { Eraser } from "lucide-react";
import type { Context } from "@/components/workspace/context";
import {
  clearAliasCache,
  clearCache,
  clearWorkspaceCache,
  getGetWorkspaceCachingQueryKey,
  getListCacheEntriesQueryKey,
  type ConnectionInfo,
} from "@/lib/api/generated";
import { Confirm } from "@/ui/organisms/confirm";

export function ClearCache({
  ctx,
  revision,
  row,
  alias,
  compact = false,
}: Readonly<{
  ctx: Context;
  revision: number;
  row?: ConnectionInfo;
  alias?: string;
  compact?: boolean;
}>) {
  const client = useQueryClient();
  let title;
  if (row) title = "Clear " + row.name + "?";
  else if (alias) title = "Clear responses for " + alias + "?";
  else title = "Clear all workspace caches?";
  function clearDescription() {
    if (row) return "Remove every response stored in " + row.name + ".";
    return alias
      ? "Remove responses routed through " + alias + " in this workspace."
      : "Remove all saved responses from every cache in this workspace.";
  }
  function clearLabel() {
    if (row) return "Clear cache";
    return alias ? "Clear responses" : "Clear all";
  }
  return (
    <Confirm
      label={clearLabel()}
      title={title}
      compact={compact}
      busy={ctx.busy}
      icon={<Eraser />}
      action={() =>
        ctx.run(async () => {
          if (row) await clearCache(row.id, { revision }, ctx.options);
          else if (alias) await clearAliasCache(alias, ctx.options);
          else await clearWorkspaceCache({ revision }, ctx.options);
          await Promise.all([
            client.invalidateQueries({
              queryKey: getGetWorkspaceCachingQueryKey(),
            }),
            row &&
              client.invalidateQueries({
                queryKey: getListCacheEntriesQueryKey(row.id),
              }),
          ]);
        }, "Cached responses cleared.")
      }
    >
      {clearDescription()} Connections, settings and chat history stay intact.
    </Confirm>
  );
}
