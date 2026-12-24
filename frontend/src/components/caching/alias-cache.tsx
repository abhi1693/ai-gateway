import { Layers, Zap } from "lucide-react";
import type { EditorProps } from "@/components/aliases/controls";
import {
  useGetWorkspaceCaching,
  type CachePolicy,
  type ResponsePolicy,
  type WorkspaceInfo,
} from "@/lib/api/generated";
import { Select } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { DetailSection } from "@/ui/templates/detail";
import { AliasPreview } from "./alias-preview";
import { ConnectionSelect } from "./connection-select";
import { Lifetime } from "./lifetime";
import { LoadState } from "./load-state";
import { PolicyChoice } from "./policy-choice";
import { ReuseMode } from "./reuse-mode";
import { effective, policies, validTTL, workspace } from "./policy";

const choices = { inherit: "Inherit", on: "On", off: "Off" };
export function AliasCache({
  alias,
  change,
  graph,
}: EditorProps & { graph: WorkspaceInfo["aliases"] }) {
  const query = useGetWorkspaceCaching();
  const config = query.data;
  if (!config) return <LoadState query={query} />;
  const { response = {}, prompt = {} } = alias.cache ?? {};
  const result = effective(alias, config);
  const parent = workspace(config);
  function update(values: Partial<CachePolicy>) {
    change({ cache: { ...alias.cache, ...values } });
  }
  function edit(values: Partial<ResponsePolicy>) {
    update({ response: { ...response, ...values } });
  }
  function why(layer: "response" | "prompt") {
    const prior = parent[layer];
    if (prior.value === "off")
      return (
        "Disabled by " +
        prior.source +
        ". The saved override takes effect when allowed."
      );
    if (alias.enabled === false) return "This alias is disabled.";
    const selected = alias.cache?.[layer]?.policy ?? "inherit";
    if (selected === "inherit")
      return "Workspace default · " + policies[prior.value];
    if (selected === "on") return "Enabled for this alias.";
    return "Disabled for this alias and routes through it.";
  }
  const writes = prompt.allow_explicit_writes;
  const exact = result.mode === "exact";
  return (
    <div className="cache-view detail-layout">
      <div className="detail-stack">
        <DetailSection title="Response caching" icon={Layers}>
          <div className="detail-stack">
            <PolicyChoice
              label="Use for this alias"
              choices={choices}
              value={response.policy ?? "inherit"}
              change={(policy) => edit({ policy })}
              hint={why("response")}
            />
            <ReuseMode
              value={response.mode}
              inherited={parent.mode}
              change={(mode) => edit({ mode })}
            />
            <div className="cache-pair">
              {(exact || response.connection_id) && (
                <ConnectionSelect
                  config={config}
                  inherit
                  value={response.connection_id ?? "inherit"}
                  change={(id) =>
                    edit({ connection_id: id === "inherit" ? null : id })
                  }
                />
              )}
              {(exact || !validTTL(response.ttl_seconds)) && (
                <Lifetime
                  value={response.ttl_seconds}
                  inherited={parent.ttl}
                  change={(ttl_seconds) => edit({ ttl_seconds })}
                />
              )}
            </div>
            {!exact && response.connection_id && (
              <small>
                Switch the connection to Inherit to release this saved
                reference.
              </small>
            )}
          </div>
        </DetailSection>
        <DetailSection title="Provider prompt caching" icon={Zap}>
          <div className="detail-stack">
            <PolicyChoice
              label="Reuse the prompt prefix"
              choices={choices}
              value={prompt.policy ?? "inherit"}
              change={(policy) => update({ prompt: { ...prompt, policy } })}
              hint={why("prompt")}
            />
            <Field
              label="Paid prompt cache writes"
              hint="Default permits no writes here and inherits permission on nested routes. Allow requires support, pricing and budget approval. Block prevents writes on every route through this alias."
            >
              {(p) => {
                function writePolicy() {
                  if (writes == null) return "inherit";
                  return writes ? "allow" : "block";
                }
                return (
                  <Select
                    {...p}
                    value={writePolicy()}
                    onChange={(e) =>
                      update({
                        prompt: {
                          ...prompt,
                          allow_explicit_writes:
                            e.target.value === "inherit"
                              ? null
                              : e.target.value === "allow",
                        },
                      })
                    }
                  >
                    <option value="inherit">Default</option>
                    <option value="allow">Allow</option>
                    <option value="block">Block</option>
                  </Select>
                );
              }}
            </Field>
          </div>
        </DetailSection>
      </div>
      <AliasPreview alias={alias} config={config} graph={graph} />
    </div>
  );
}
