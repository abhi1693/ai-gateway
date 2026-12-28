"use client";

import { canManage } from "@/features/workspace/context";
import { references } from "@/features/aliases/graph";
import { AliasLinks } from "@/features/aliases/alias-links";
import { Summary as CostSummary } from "@/features/costs/summary";
import type { ReactNode } from "react";
import { Plug } from "lucide-react";
import type { WorkspaceInfo } from "@/lib/api/generated";
import { Link } from "@/ui/atoms";
import { DetailHeader, DetailSection } from "@/ui/organisms/detail";
import { ProviderModels } from "./provider-models";
import { PublishedModels } from "./published-models";
import { Table } from "@/ui/organisms/table";
import { ProviderSummary } from "./provider-summary";
import { ProviderIcon } from "./provider-icon";
import { href, type Connection } from "./connections";
import { authMethods, authLabel, base, type Group } from "./directory";
import { ProviderActions } from "./provider-actions";

export function ProviderAccounts({
  data,
  group,
  actions,
}: Readonly<{
  data: WorkspaceInfo;
  group: Group;
  actions: (account: Connection) => ReactNode;
}>) {
  const { id, accounts, choice } = group;
  const editable = canManage(data.role);
  const catalog = choice && !id.startsWith("custom-");
  const aliases = (c: Connection) => references(data.aliases, c.name);
  const renderModels = () => {
    if (accounts.length)
      return <ProviderModels accounts={accounts} data={data} />;
    return catalog && !choice.local ? (
      <PublishedModels data={data} provider={id} />
    ) : null;
  };
  return (
    <>
      <DetailHeader
        title={group.name}
        icon={<ProviderIcon id={choice?.icon ?? id} />}
        back={{ href: base, label: "Provider accounts" }}
        actions={editable && <ProviderActions group={group} />}
      >
        {choice?.local && <span>Self-hosted</span>}
        {choice && (
          <span>
            {authMethods(choice)
              .map((m) => authLabel(choice, m))
              .join(" · ")}
          </span>
        )}
        {catalog && <Link href={"/providers/" + id}>Provider catalog</Link>}
      </DetailHeader>
      {choice?.profile && (
        <div className="catalog-view">
          <ProviderSummary profile={choice.profile} />
        </div>
      )}
      {catalog && (
        <CostSummary filters={{ provider: id, group: "connection" }} showTop />
      )}
      <div className="detail-stack">
        <DetailSection
          title="Accounts"
          icon={Plug}
          action={
            accounts.length > 0 && <span>{accounts.length} connected</span>
          }
        >
          {!accounts.length ? (
            <>
              <h3>No accounts connected</h3>
              {editable && (
                <p className="detail-note">
                  Add an account to use {group.name} models in this workspace.
                </p>
              )}
            </>
          ) : (
            <Table
              compact
              label="provider accounts"
              rows={accounts}
              rowId={(c) => c.name}
              empty="No matching accounts."
              columns={[
                {
                  label: "Account",
                  value: (c) => c.name,
                  render: (c) => <Link href={href(c)}>{c.name}</Link>,
                },
                ...(choice?.local
                  ? [
                      {
                        label: "API base URL",
                        value: (c: Connection) =>
                          data.providers[c.name]?.base_url ?? "—",
                      },
                    ]
                  : []),
                { label: "Authentication", value: (c) => c.auth },
                ...(accounts.some((c) => aliases(c).length)
                  ? [
                      {
                        label: "Aliases",
                        value: (c: Connection) => aliases(c).join(", "),
                        render: (c: Connection) => (
                          <AliasLinks names={aliases(c)} />
                        ),
                      },
                    ]
                  : []),
                ...(editable
                  ? [{ label: "Actions", rowAction: true, render: actions }]
                  : []),
              ]}
            />
          )}
        </DetailSection>
        {renderModels()}
      </div>
    </>
  );
}
