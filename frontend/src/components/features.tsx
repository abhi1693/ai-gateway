"use client";
import { Button, Select, Label } from "@/ui/atoms";

import { useSaveFeatures, type FeatureFlags } from "@/lib/api/generated";
import { Panel, type Context } from "./workspace";
import { Facts } from "./resources";
import { imageLabels } from "./image-features";

const labels = {
  structured_output: "Structured output (JSON)",
  web_search: "Web search",
  streaming: "Streaming",
  reasoning_effort: "Reasoning effort",
  ...imageLabels,
} satisfies Record<keyof FeatureFlags, string>;
const keys = Object.keys(labels) as (keyof FeatureFlags)[];
const status = (v: boolean) => (v ? "Allowed" : "Blocked");

function dependency(key: keyof FeatureFlags, flags: FeatureFlags) {
  if (
    key !== "image_generation" &&
    Object.hasOwn(imageLabels, key) &&
    flags.image_generation === false
  )
    return "Blocked by image output setting";
  if (key === "image_mask" && flags.image_editing === false)
    return "Blocked by source image editing setting";
}

export function Features({
  ctx,
  name,
  model,
  edit = false,
}: {
  ctx: Context;
  name: string;
  model?: string;
  edit?: boolean;
}) {
  const { data, options, busy, run } = ctx;
  const save = useSaveFeatures({ request: options });
  if (data.providers[name]?.provider_id === "typesafe")
    return edit ? null : (
      <Facts
        items={[
          ["Decision endpoint", <code key="endpoint">POST /v1/systemone</code>],
        ]}
      />
    );
  const policy = Object.hasOwn(data.features, name)
    ? data.features[name]
    : undefined;
  const flags = model ? policy?.models?.[model] : policy?.defaults;
  const base = (key: keyof FeatureFlags) =>
    (model ? policy?.defaults?.[key] : null) ??
    data.feature_defaults[key] ??
    false;
  if (!edit) {
    const effective = Object.fromEntries(
      keys.map((key) => [key, flags?.[key] ?? base(key)]),
    );
    return (
      <Facts
        items={keys.map((k) => [
          labels[k],
          dependency(k, effective) ??
            status(effective[k]) + (flags?.[k] == null ? " · inherited" : ""),
        ])}
      />
    );
  }
  return (
    <Panel title={model ? "Model features" : "Default features"}>
      <p>
        {model
          ? "Inherit each setting from this provider account or override it for this model."
          : "These permissions apply to all models on this provider account unless a model overrides them."}{" "}
        The upstream model must support each requested feature.
      </p>
      <form
        key={JSON.stringify(flags)}
        onSubmit={(e) => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          const next = readFeatures(form);
          void run(
            () =>
              save.mutateAsync({
                name,
                data: { revision: data.revision, model, flags: next },
              }),
            "Feature settings saved.",
          );
        }}
      >
        <FeatureFields flags={flags} base={base} busy={busy} />
        <div className="actions wide">
          <Button variant="primary" disabled={busy}>
            Save features
          </Button>
        </div>
      </form>
    </Panel>
  );
}

export function readFeatures(form: FormData) {
  const next: FeatureFlags = {};
  for (const k of keys) {
    const v = form.get(k);
    if (v === "allow" || v === "block") next[k] = v === "allow";
  }

  return next;
}

export function FeatureFields({
  flags,
  base,
  busy,
}: {
  flags?: FeatureFlags;
  base?: (key: keyof FeatureFlags) => boolean;
  busy: boolean;
}) {
  return (
    <>
      {keys.map((k) => (
        <Label key={k}>
          {labels[k]}
          <Select
            disabled={busy}
            name={k}
            defaultValue={
              flags?.[k] == null ? "" : flags[k] ? "allow" : "block"
            }
          >
            <option value="">
              {base
                ? "Inherit · " + status(base(k))
                : "Inherit from provider account"}
            </option>
            <option value="allow">Allow</option>
            <option value="block">Block</option>
          </Select>
        </Label>
      ))}
      <small className="wide">
        Image output is required for generation and edits. Masks also require
        source image editing. Only models with matching capabilities can run a
        job.
      </small>
      <small className="wide">
        Web search lets clients request hosted search with{" "}
        <code>web_search_options</code>. Searches may share queries externally
        and incur charges.
      </small>
    </>
  );
}

export function PoolFeatureSummary({ flags }: { flags?: FeatureFlags }) {
  return (
    <Facts
      items={keys.map((k) => [
        labels[k],
        dependency(k, flags ?? {}) ??
          (flags?.[k] == null
            ? "Inherit from provider account"
            : status(flags[k])),
      ])}
    />
  );
}
