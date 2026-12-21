import { useState } from "react";
import {
  getGetPlaygroundCapabilitiesQueryKey,
  useGetPlaygroundCapabilities,
} from "@/lib/api/generated";
import {
  availableTokens,
  problem,
  useTargetCatalog,
} from "@/components/inference";
import type { Context } from "@/components/workspace/context";

export function useTargets(
  ctx: Context,
  output: string,
  initial: { token?: string; target?: string; scope?: string },
) {
  const { tokens, owner, revision } = ctx.data;
  const available = availableTokens(tokens);
  const [token, setToken] = useState(
    initial.token ?? (available.length === 1 ? available[0].id : ""),
  );
  const [target, setTarget] = useState(initial.target ?? "");
  const [scope, setScope] = useState(initial.scope);
  const selected = available.some((t) => t.id === token);
  const catalog = useTargetCatalog(ctx, token, output, scope);
  const item = catalog.data?.find((row) => row.id === target);
  const listed = !!item;
  const params = { revision, token_id: token, target };
  const ready = selected && listed;
  const check = useGetPlaygroundCapabilities(params, {
    query: {
      queryKey: [...getGetPlaygroundCapabilitiesQueryKey(params), owner],
      enabled: ready,
      staleTime: 30000,
    },
  });
  const capabilities = ready ? check.data : undefined;
  const variants = capabilities?.variants ?? [];
  const pending = selected && (catalog.isLoading || (ready && check.isLoading));
  const error = !selected
    ? token
      ? "This token is no longer available. Select an active API token."
      : ""
    : pending
      ? ""
      : catalog.isError
        ? problem(catalog.error)
        : target && !listed
          ? "This target is unavailable for the chosen token and output. Choose another target or change the format."
          : !catalog.data?.length
            ? "No matching targets. Check this token’s access, provider accounts and output format."
            : ready && check.isError
              ? problem(check.error)
              : ready && !variants.length
                ? "No models are available for this target."
                : "";
  return {
    token,
    setToken,
    target,
    setTarget,
    scope,
    setScope,
    available,
    selected,
    pending,
    error,
    capabilities,
    variants,
    isAlias: item?.is_alias ?? false,
    choices: catalog.data ?? [],
    ready: ready && !!variants.length && !error,
  };
}

export type Targets = ReturnType<typeof useTargets>;
