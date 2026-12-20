import { useState, useEffect } from "react";
import { KeyRound, Keyboard, Layers, List, Plug, Route, X } from "lucide-react";
import {
  getGetPlaygroundCapabilitiesQueryKey,
  getListPlaygroundTargetsQueryKey,
  useGetPlaygroundCapabilities,
  useListPlaygroundTargets,
} from "@/lib/api/generated";
import { Button, Icon, IconButton, Input, Link, Select } from "@/ui/atoms";
import { Combobox } from "@/ui/molecules/fields";
import { availableTokens, problem } from "../inference";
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
  const [manual, setManual] = useState(!!initial.target);
  const [typed, lookup] = useState(target.trim());
  useEffect(() => {
    if (!manual) return;
    const timer = setTimeout(() => lookup(target.trim()), 350);
    return () => clearTimeout(timer);
  }, [target, manual]);
  const selected = available.some((t) => t.id === token);
  const list = {
    revision,
    token_id: token,
    ...(scope ? { source: scope } : {}),
    ...(output === "image"
      ? { image: true }
      : output === "video"
        ? { video: true }
        : {}),
  };
  const catalog = useListPlaygroundTargets(list, {
    query: {
      enabled: selected && !manual,
      queryKey: [...getListPlaygroundTargetsQueryKey(list), owner],
    },
  });
  const params = { revision, token_id: token, target: target.trim() };
  const listed = catalog.data?.includes(target);
  const ready =
    selected &&
    !!target.trim() &&
    (manual ? typed === target.trim() : !!listed);
  const check = useGetPlaygroundCapabilities(params, {
    query: {
      queryKey: [...getGetPlaygroundCapabilitiesQueryKey(params), owner],
      enabled: ready,
      staleTime: 30000,
    },
  });
  const capabilities = ready ? check.data : undefined;
  const variants = capabilities?.variants ?? [];
  const pending =
    selected &&
    ((!manual && catalog.isLoading) ||
      (manual && typed !== target.trim()) ||
      (ready && check.isLoading));
  const error = !selected
    ? token
      ? "This token is no longer available. Select an active API token."
      : ""
    : pending
      ? ""
      : !manual && catalog.isError
        ? problem(catalog.error)
        : !manual && target && !listed
          ? "This target is unavailable for the chosen token and output. Choose another target or change the format."
          : !manual && !catalog.data?.length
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
    manual,
    setManual,
    available,
    selected,
    pending,
    error,
    capabilities,
    variants,
    choices: catalog.data ?? [],
    ready: ready && !!variants.length && !error,
  };
}
export type Targets = ReturnType<typeof useTargets>;

function service(id: string) {
  return id.startsWith("route/")
    ? Route
    : id.startsWith("pool/")
      ? Layers
      : Plug;
}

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
    manual,
    setManual,
    selected,
    available,
    choices,
    pending,
  } = data;
  const prompt =
    output === "image"
      ? "Choose an image model or route"
      : output === "video"
        ? "Choose a video model or route"
        : "Choose a model or route";
  function update(id: string) {
    setTarget(id);
    change();
  }
  const placeholder = !selected
    ? "Choose a token first"
    : pending && !target
      ? "Loading targets…"
      : prompt;
  const options =
    target && !choices.includes(target) ? [target, ...choices] : choices;
  return (
    <>
      <div className="pg-target-bar">
        <div className="pg-model">
          {manual ? (
            <Input
              aria-label="Target"
              autoComplete="off"
              spellCheck={false}
              maxLength={320}
              placeholder="provider/account/model or route/name"
              value={target}
              disabled={busy}
              onChange={(e) => update(e.target.value)}
            />
          ) : (
            <Combobox
              label="Target"
              disabled={busy || !selected}
              value={target}
              choices={[
                { value: "", label: placeholder, icon: <Icon icon={Layers} /> },
                ...options.map((id) => ({
                  value: id,
                  label: id,
                  icon: <Icon icon={service(id)} />,
                })),
              ]}
              onChange={update}
            />
          )}
          <IconButton
            variant="quiet"
            icon={manual ? List : Keyboard}
            label={manual ? "Browse targets" : "Enter target manually"}
            disabled={busy}
            onClick={() => {
              setManual(!manual);
              if (scope) setScope(undefined);
            }}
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
