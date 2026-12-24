import { references } from "@/components/aliases/graph";
import { AliasLinks } from "@/components/aliases/alias-links";
import { Summary as CostSummary } from "@/components/costs/summary";
import { requestLink } from "@/components/monitoring/links";
import { OpenPlayground } from "@/components/playground/open-playground";
import { DetailHeader, DetailSection, DetailList } from "@/ui/templates/detail";
import {
  getConnections,
  href as accountHref,
} from "@/components/providers/connections";
import { ProviderIcon } from "@/components/providers/provider-icon";
import { AccountLimits } from "@/components/providers/account-limits";
import { Badge, Link } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import { ModelInsights } from "./model-insights";
import type { Model } from "@/components/workspace-models";
import { Features } from "@/components/features/features";
import { Route } from "lucide-react";
import type { Context } from "@/components/workspace/context";

export function ModelDetail({
  ctx,
  row,
  actions,
}: Readonly<{
  ctx: Context;
  row: Model;
  actions: React.ReactNode;
}>) {
  const { data } = ctx;
  const account = getConnections(data).find((c) => c.name === row.provider);
  const direct = row.provider + "/" + row.name;
  const aliases = references(data.aliases, row.provider, row.name);
  const policy = data.features[row.provider];
  const image =
    !!row.info?.image_profile &&
    (policy?.models?.[row.name]?.image_generation ??
      policy?.defaults?.image_generation ??
      data.feature_defaults.image_generation ??
      false);
  const canRun =
    row.enabled &&
    row.visible &&
    account?.id !== "typesafe" &&
    (image || row.info?.values.output_text !== false);

  return (
    <>
      <DetailHeader
        back={{ href: "/models?view=workspace", label: "Workspace models" }}
        icon={account && <ProviderIcon id={account.id} />}
        title={row.name}
        badge={
          <Badge muted={!row.enabled || !row.visible}>
            {!row.visible
              ? "Outside current catalog"
              : row.enabled
                ? "Enabled"
                : "Disabled"}
          </Badge>
        }
        actions={
          <>
            {canRun && (
              <OpenPlayground variant="primary" target={direct} image={image}>
                {image ? "Create image" : "Open Playground"}
              </OpenPlayground>
            )}
            {actions}
          </>
        }
      >
        {account ? (
          <Link href={accountHref(account)}>
            {account.brand} / {row.provider}
          </Link>
        ) : (
          row.provider
        )}
        <span>{row.explicit ? "Workspace rule" : "Automatic access"}</span>
        {!!row.defaults.length && <span>Default model</span>}
      </DetailHeader>
      {data.connection_ids?.[row.provider] && (
        <CostSummary
          filters={{
            connection: data.connection_ids[row.provider],
            model: row.name,
            group: "operation",
          }}
        />
      )}
      <div className="detail-layout">
        <div className="detail-stack">
          <DetailSection title="Model IDs" icon={Route}>
            <DetailList
              items={[
                [
                  "Direct model ID",
                  <CopyField
                    key="direct"
                    inline
                    label="direct model ID"
                    value={direct}
                  />,
                ],
                ...(aliases.length
                  ? [
                      [
                        "Referenced by",
                        <AliasLinks key="aliases" names={aliases} />,
                      ] as [string, React.ReactNode],
                    ]
                  : []),
              ]}
            />
            {!row.visible && (
              <p className="detail-note">
                This model is missing from the latest provider catalog.
                Workspace access is {row.enabled ? "enabled" : "disabled"}.
              </p>
            )}
          </DetailSection>
          <ModelInsights
            info={row.info}
            requests={requestLink({
              model: row.name,
              connection: row.provider,
            })}
          />
        </div>
        <div className="detail-stack">
          <Features ctx={ctx} name={row.provider} model={row.name} />
          {row.quota && (
            <AccountLimits
              quota={row.quota}
              subscription={row.info?.subscription ?? false}
            />
          )}
        </div>
      </div>
    </>
  );
}
