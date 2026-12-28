import { useState } from "react";
import {
  ChevronRight,
  HardDrive,
  Layers,
  ShieldCheck,
  Zap,
} from "lucide-react";
import { canManage, type Context } from "@/features/workspace/context";
import {
  saveAccountCaching,
  saveWorkspaceCaching,
  type AccountCaching,
  type Defaults,
  type WorkspaceCaching,
} from "@/lib/api/generated";
import { organizationHref, visit } from "@/lib/navigation";
import { Button, Form, Link } from "@/ui/atoms";
import { DetailList, DetailSection } from "@/ui/organisms/detail";
import { ConnectionSelect } from "./connection-select";
import { Lifetime } from "./lifetime";
import { PolicyChoice } from "./policy-choice";
import { ReuseMode } from "./reuse-mode";
import {
  apply,
  bytes,
  connectionName,
  duration,
  gateway,
  modes,
  policies,
  validTTL,
} from "./policy";

export function DefaultsForm({
  ctx,
  config,
}: Readonly<{
  ctx: Pick<Context, "run" | "busy" | "options" | "account">;
  config: AccountCaching | WorkspaceCaching;
}>) {
  const [revision, setRevision] = useState(config.revision);
  const [draft, setDraft] = useState(config.defaults);
  const editable = canManage(ctx.account.account.role);
  const workspace = "connections" in config ? config : null;
  const [id, setId] = useState(workspace?.connection_id ?? "local");
  const operator = gateway(config.gateway);
  const parent = workspace
    ? apply(operator, workspace.account, "account")
    : operator;
  const current = apply(parent, draft, workspace ? "workspace" : "account");
  const exact = current.mode === "exact";
  const stores = exact && current.response.value !== "off";
  const valid = validTTL(draft.ttl_seconds);
  function update(values: Partial<Defaults>) {
    setDraft((old) => ({ ...old, ...values }));
  }
  function hint(layer: "response" | "prompt") {
    const prior = parent[layer];
    if (prior.value === "off")
      return (
        "Disabled by " +
        prior.source +
        ". This setting will apply if the parent allows it."
      );
    const value = draft[layer] ?? "inherit";
    if (value === "inherit")
      return (
        "Inherits “" +
        policies[prior.value] +
        "” from the " +
        prior.source +
        "."
      );
    if (value === "off")
      return workspace
        ? "Disables reuse for every alias in this workspace."
        : "Disables reuse in every workspace, including alias overrides.";
    return value === "on"
      ? "Eligible aliases and direct models participate unless disabled."
      : "Only aliases explicitly switched on can participate.";
  }
  function save() {
    if (!editable || ctx.busy || !valid) return;
    void ctx
      .run(
        async () => {
          if (workspace) {
            await saveWorkspaceCaching(
              {
                defaults: draft,
                revision,
                account_revision: workspace.account_revision,
                connection_id: id,
              },
              ctx.options,
            );
            visit("/caching");
          } else {
            const saved = await saveAccountCaching(
              { revision, defaults: draft },
              ctx.options,
            );
            setRevision(saved.revision);
          }
        },
        workspace ? "Workspace defaults saved." : "Account defaults saved.",
      )
      .then((error) => {
        if (error)
          document
            .querySelector(".content > [role=alert]")
            ?.scrollIntoView({ block: "center" });
      });
  }
  const choices = { inherit: "Inherit", ...policies };
  return (
    <Form className="cache-view detail-layout" onSubmit={save}>
      {editable && (
        <div className="detail-stack">
          <DetailSection title="Response caching" icon={Layers}>
            <div className="detail-stack">
              <PolicyChoice
                label="Response caching"
                caption="Enable for"
                choices={choices}
                value={draft.response ?? "inherit"}
                change={(response) => update({ response })}
                hint={hint("response")}
              />
              <ReuseMode
                value={draft.mode}
                inherited={parent.mode}
                change={(mode) => update({ mode })}
              />
              <div className="cache-pair">
                {workspace && (
                  <ConnectionSelect
                    config={workspace}
                    value={id}
                    change={setId}
                  />
                )}
                {(exact || !valid) && (
                  <Lifetime
                    value={draft.ttl_seconds}
                    inherited={parent.ttl}
                    change={(ttl_seconds) => update({ ttl_seconds })}
                  />
                )}
              </div>
            </div>
          </DetailSection>
          <DetailSection title="Provider prompt caching" icon={Zap}>
            <PolicyChoice
              label="Provider prompt caching"
              caption="Enable for"
              choices={choices}
              value={draft.prompt ?? "inherit"}
              change={(prompt) => update({ prompt })}
              hint={hint("prompt")}
            />
            <p className="detail-note">
              Supported providers can reuse a shared prompt prefix. Each new
              answer still calls the provider. Paid cache writes require
              explicit alias permission.
            </p>
          </DetailSection>
          <div className="actions">
            {workspace && (
              <Link variant="secondary" href="/caching">
                Cancel
              </Link>
            )}
            <Button
              type="submit"
              disabled={!valid || ctx.busy}
              variant="primary"
            >
              Save defaults
            </Button>
          </div>
        </div>
      )}
      <div className="detail-stack">
        <DetailSection
          title={
            workspace
              ? "Effective workspace policy"
              : "Effective account policy"
          }
          icon={ShieldCheck}
        >
          <DetailList
            omitEmpty
            items={[
              ["Responses", policies[current.response.value]],
              [
                "Mode",
                current.response.value === "off" ? "—" : modes[current.mode],
              ],
              [
                "Cache",
                workspace && stores ? connectionName(workspace, id) : null,
              ],
              ["Lifetime", stores ? duration(current.ttl) : "—"],
              ["Prompt reuse", policies[current.prompt.value]],
            ]}
          />
          <div className="detail-foot">
            {workspace ? (
              <Link href={organizationHref("/caching")}>
                Account defaults <ChevronRight />
              </Link>
            ) : (
              <small>Each workspace owns its cache connections.</small>
            )}
          </div>
        </DetailSection>
        <DetailSection title="Gateway limits" icon={HardDrive}>
          <DetailList
            items={[
              [
                "Shared memory",
                bytes(config.gateway.response_cache_max_bytes ?? 0),
              ],
              [
                "Maximum entry",
                bytes(config.gateway.response_cache_max_entry_bytes ?? 0),
              ],
              ["Time to live", "1 second to 24 hours"],
            ]}
          />
          <p className="detail-note">
            The memory limit applies across all workspaces on this router.
          </p>
        </DetailSection>
        <p className="cache-note">
          Off blocks overrides. Changing a policy clears affected entries and
          preserves alias settings.
        </p>
      </div>
    </Form>
  );
}
