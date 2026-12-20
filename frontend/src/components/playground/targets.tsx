import { useState } from "react";
import { KeyRound, Layers, Plug, Route, X } from "lucide-react";
import {
  getGetPlaygroundCapabilitiesQueryKey,
  useGetPlaygroundCapabilities,
} from "@/lib/api/generated";
import { Button, Combobox, Icon, Link, Select } from "@/ui/atoms";
import { availableTokens, problem, useTargetCatalog } from "../inference";
import type { Context } from "../workspace";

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

export function TargetBar({
  data,
  busy,
  output,
  change,
}: {
  data: Targets;
  busy: boolean;
  output: string;
  change: () => void;
}) {
  const {
    token,
    setToken,
    target,
    setTarget,
    scope,
    setScope,
    selected,
    available,
    choices,
    pending,
  } = data;
  const prompt =
    output === "image"
      ? "Choose an image model or alias"
      : output === "video"
        ? "Choose a video model or alias"
        : "Choose a model or alias";
  function update(id: string) {
    setTarget(id);
    change();
  }
  const placeholder = !selected
    ? "Choose a token first"
    : pending && !choices.length
      ? "Loading targets…"
      : prompt;
  return (
    <>
      <div className="pg-target-bar">
        <div className="pg-model">
          <Combobox
            label="Target"
            disabled={busy || !selected || !choices.length}
            value={choices.some((item) => item.id === target) ? target : ""}
            choices={[
              {
                value: "",
                label: placeholder,
                disabled: true,
                icon: <Icon icon={Layers} />,
              },
              ...choices.map(({ id, is_alias }) => ({
                value: id,
                label: id,
                group: is_alias ? "Aliases" : "Provider models",
                icon: <Icon icon={is_alias ? Route : Plug} />,
              })),
            ]}
            onChange={update}
          />
        </div>
        <div className="pg-token">
          <Icon icon={KeyRound} />
          <Select
            aria-label="API token"
            title="API token"
            value={selected ? token : ""}
            disabled={busy || !available.length}
            onChange={(e) => {
              setToken(e.currentTarget.value);
              change();
            }}
          >
            <option value="" disabled>
              {available.length ? "Choose API token" : "No active tokens"}
            </option>
            {available.map((t) => (
              <option value={t.id} key={t.id}>
                {t.name} · {t.id.slice(0, 8)}
              </option>
            ))}
          </Select>
        </div>
      </div>
      {scope && (
        <div className="pg-scope">
          <span>Models from {scope}</span>
          <Button
            variant="quiet"
            disabled={busy}
            onClick={() => {
              setScope(undefined);
              update("");
            }}
          >
            <Icon icon={X} />
            Show all targets
          </Button>
        </div>
      )}
      {!available.length && (
        <div className="pg-scope">
          Choose an active token to apply its permissions and limits.{" "}
          <Link href="/tokens/add">Create API token</Link>
        </div>
      )}
      {!!data.error && (
        <div className="pg-scope" role="alert">
          {data.error}
        </div>
      )}
    </>
  );
}
