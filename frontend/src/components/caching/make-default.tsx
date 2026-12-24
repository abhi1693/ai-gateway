import { useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { Button } from "@/ui/atoms";
import type { Context } from "@/components/workspace/context";
import {
  saveWorkspaceCaching,
  getGetWorkspaceCachingQueryKey,
  type WorkspaceCaching,
  type ConnectionInfo,
} from "@/lib/api/generated";

export function MakeDefault({
  ctx,
  config,
  row,
}: Readonly<{
  ctx: Context;
  config: WorkspaceCaching;
  row: ConnectionInfo;
}>) {
  const client = useQueryClient();
  if (row.id === config.connection_id || !row.available) return null;
  return (
    <Button
      disabled={ctx.busy}
      aria-label={"Make " + row.name + " the default"}
      onClick={() =>
        void ctx.run(async () => {
          await saveWorkspaceCaching(
            {
              revision: config.revision,
              account_revision: config.account_revision,
              defaults: config.defaults,
              connection_id: row.id,
            },
            ctx.options,
          );
          await client.invalidateQueries({
            queryKey: getGetWorkspaceCachingQueryKey(),
          });
        }, row.name + " is now the workspace default.")
      }
    >
      <Check />
      Make default
    </Button>
  );
}
