"use client";

import {
  CircuitSettings,
  readCircuit,
} from "@/components/providers/circuit-settings";
import { Check, Minus, ShieldCheck, Workflow } from "lucide-react";
import { DetailList, DetailSection } from "@/ui/organisms/detail";
import { Form, Button, Icon } from "@/ui/atoms";
import { useSaveFeatures, type FeatureFlags } from "@/lib/api/generated";
import { Panel } from "@/components/workspace/panel";
import type { Context } from "@/components/workspace/context";
import { labels, keys, status, dependency, readFeatures } from "./flags";
import { FeatureFields } from "./feature-fields";

export function Features({
  ctx,
  name,
  model,
  edit = false,
}: Readonly<{
  ctx: Context;
  name: string;
  model?: string;
  edit?: boolean;
}>) {
  const { data, options, busy, run } = ctx;
  const save = useSaveFeatures({ request: options });
  if (data.providers[name]?.provider_id === "typesafe")
    return edit ? null : (
      <DetailSection title="Decision API" icon={Workflow}>
        <DetailList
          items={[
            [
              "Decision endpoint",
              <code key="endpoint">POST /v1/systemone</code>,
            ],
          ]}
        />
      </DetailSection>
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
    const overrides = keys.some((k) => flags?.[k] != null);
    const renderImageOptions = () => {
      if (effective.image_generation === false)
        return (
          <p className="detail-note">
            Image output is required for editing, references and masks.
          </p>
        );
      return effective.image_editing === false ? (
        <p className="detail-note">
          Source image editing is required for masks.
        </p>
      ) : null;
    };
    function inheritanceNote() {
      if (model)
        return overrides
          ? "Unmarked settings come from the provider account."
          : "All settings come from the provider account.";
      return "Models inherit these settings unless they have an override.";
    }
    return (
      <DetailSection
        title={model ? "Workspace permissions" : "Default permissions"}
        icon={ShieldCheck}
      >
        <p className="detail-note">
          {inheritanceNote()} Allowed features still require model support.
        </p>
        <dl className="permission-list">
          {keys.map((k) => {
            const reason = dependency(k, effective);
            const allowed = !reason && effective[k];
            return (
              <div key={k}>
                <dt>
                  {labels[k]}
                  {flags?.[k] != null && <small>Override</small>}
                </dt>
                <dd data-allowed={allowed}>
                  <Icon icon={allowed ? Check : Minus} />
                  {status(allowed)}
                </dd>
              </div>
            );
          })}
        </dl>
        {renderImageOptions()}
      </DetailSection>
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
      <Form
        key={JSON.stringify(flags)}
        onSubmit={(form) => {
          const next = readFeatures(form);
          void run(
            () =>
              save.mutateAsync({
                name,
                data: {
                  revision: data.revision,
                  model,
                  flags: next,
                  circuit_breaker: readCircuit(form),
                },
              }),
            "Feature settings saved.",
          );
        }}
      >
        <FeatureFields flags={flags} base={base} busy={busy} />
        {!model && (
          <CircuitSettings current={policy?.circuit_breaker} disabled={busy} />
        )}
        <div className="actions wide">
          <Button type="submit" variant="primary" disabled={busy}>
            Save features
          </Button>
        </div>
      </Form>
    </Panel>
  );
}
