import { useState } from "react";
import {
  useUpdateConnection,
  type ConnectionUpdate,
  useTestConnection,
  type ProviderCredentials,
  type ConnectionReport,
} from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { visit, replacePage } from "@/lib/navigation";
import type { Context } from "@/components/workspace/context";

// A draft may contain a credential. Never queue it offline or retain it for retry.
export const mutation = {
  gcTime: 0,
  retry: false,
  networkMode: "always",
} as const;

export function useAccountUpdate(
  ctx: Pick<Context, "options" | "run" | "data">,
) {
  const update = useUpdateConnection({ request: ctx.options, mutation });
  return (current: string, changes: Omit<ConnectionUpdate, "revision">) =>
    ctx.run(
      async () => {
        try {
          await update.mutateAsync({
            name: current,
            data: { ...changes, revision: ctx.data.revision },
          });
        } finally {
          update.reset();
        }
        const destination =
          "/providers/connections/" +
          (changes.subscription ? "codex-" : "provider-") +
          changes.name;
        if (changes.name === current) visit(destination);
        else replacePage(destination);
      },
      changes.name === current
        ? "Provider account updated."
        : "Provider account renamed.",
    );
}

export function useConnectionCheck(
  ctx: Pick<Context, "options">,
  account?: string,
) {
  const test = useTestConnection({ request: ctx.options, mutation });
  const [result, setResult] = useState<ConnectionReport | string>();
  async function check(settings?: ProviderCredentials) {
    setResult(undefined);
    try {
      setResult(await test.mutateAsync({ data: { account, settings } }));
    } catch (e) {
      setResult(
        e instanceof ApiError
          ? e.message
          : "Could not reach AI Gateway. Try again.",
      );
    } finally {
      test.reset();
    }
  }
  return {
    check,
    result,
    pending: test.isPending,
    clear: () => setResult(undefined),
  };
}
