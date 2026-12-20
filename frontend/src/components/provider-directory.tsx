"use client";

import { Summary as CostSummary } from "./costs/shared";
import { useState, type ReactNode } from "react";
import { ChevronRight, Plus, Plug } from "lucide-react";
import type { ProviderChoice, WorkspaceInfo } from "@/lib/api/generated";
import { Button, Link, Badge } from "@/ui/atoms";
import { DetailHeader, DetailSection } from "@/ui/templates/detail";
import { ProviderModels, PublishedModels } from "./provider-models";
import { SearchField } from "@/ui/molecules/fields";
import { Table } from "@/ui/organisms/table";
import {
  ProviderIcon,
  getConnections,
  href,
  type Connection,
} from "./connections";

export const methodLabels = {
  oauth: "OAuth",
  api_key: "API key",
  keyless: "No key",
};
export function authMethods(provider: Pick<ProviderChoice, "methods">) {
  return provider.methods.filter(
    (m) => m !== "keyless" || !provider.methods.includes("api_key"),
  );
}
export function authLabel(
  provider: Pick<ProviderChoice, "methods">,
  method: keyof typeof methodLabels,
) {
  return method === "api_key" && provider.methods.includes("keyless")
    ? "API key optional"
    : methodLabels[method];
}
const base = "/providers/connections";
export const groupHref = (id: string) =>
  base + "?provider=" + encodeURIComponent(id);

type Group = {
  id: string;
  name: string;
  choice?: ProviderChoice;
  accounts: Connection[];
};

export function providerGroups(data: WorkspaceInfo) {
  const groups = new Map<string, Group>();
  for (const choice of data.provider_catalog) {
    groups.set(choice.id, {
      id: choice.id,
      name: choice.name,
      choice,
      accounts: [],
    });
  }
  // A connected account can outlive the operator's catalog entry.
  for (const account of getConnections(data)) {
    const group = groups.get(account.id) ?? {
      id: account.id,
      name: account.brand,
      accounts: [] as Connection[],
    };
    group.accounts.push(account);
    groups.set(account.id, group);
  }
  return [...groups.values()].sort((a, b) => a.name.localeCompare(b.name));
}

export function ProviderDirectory({
  data,
  choose,
}: {
  data: WorkspaceInfo;
  choose?: (choice: ProviderChoice) => void;
}) {
  const [search, setSearch] = useState("");
  const needle = search.trim().toLowerCase();
  const visible = providerGroups(data).filter(
    (group) =>
      (!choose || group.choice?.methods.length) &&
      [group.name, group.id, ...group.accounts.map((a) => a.name)].some((x) =>
        x.toLowerCase().includes(needle),
      ),
  );
  const sections = [
    { title: "Configured", groups: visible.filter((g) => g.accounts.length) },
    {
      title: "Available",
      groups: visible.filter((g) => !g.accounts.length && !g.choice?.local),
    },
    {
      title: "Self-hosted",
      groups: visible.filter((g) => !g.accounts.length && g.choice?.local),
    },
  ];
  return (
    <div className="provider-directory">
      <div className="directory-tools">
        <p>
          {choose
            ? "Select a service to add another account."
            : "Manage OAuth accounts, API keys and self-hosted endpoints."}
        </p>
        <SearchField
          label="Search providers or accounts"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      {!visible.length && <p role="status">No matching providers.</p>}
      {sections.map(
        ({ title, groups }) =>
          groups.length > 0 && (
            <section key={title} aria-label={title}>
              <h2>
                {title}
                <span>{groups.length}</span>
              </h2>
              <ul>
                {groups.map(({ name, id, choice, accounts }) => {
                  const row = (
                    <>
                      <ProviderIcon id={id} />
                      <span className="directory-name">{name}</span>
                      <span className="directory-methods">
                        {!choose && accounts.length
                          ? accounts.map((a) => a.name).join(", ")
                          : choice
                            ? authMethods(choice)
                                .map((m) => authLabel(choice, m))
                                .join(" · ") || "Managed by operator"
                            : "Managed by operator"}
                      </span>
                      <span className="directory-count">
                        {accounts.length ? (
                          <Badge>
                            {accounts.length}{" "}
                            {accounts.length === 1 ? "account" : "accounts"}
                          </Badge>
                        ) : (
                          "Not configured"
                        )}
                      </span>
                      <ChevronRight aria-hidden />
                    </>
                  );
                  return (
                    <li key={id}>
                      {choose && choice ? (
                        <Button
                          type="button"
                          variant="quiet"
                          onClick={() => choose(choice)}
                        >
                          {row}
                        </Button>
                      ) : (
                        <Link
                          href={groupHref(id)}
                          aria-label={"Manage " + name + " accounts"}
                        >
                          {row}
                        </Link>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          ),
      )}
    </div>
  );
}

export function ProviderActions({ group }: { group: Group }) {
  const { choice, id } = group;
  if (!choice?.methods.length) return null;
  return (
    <Link
      variant="primary"
      href={base + "/add?provider=" + encodeURIComponent(id)}
    >
      <Plus />
      Add account
    </Link>
  );
}

export function methodDescription(
  id: string,
  method: keyof typeof methodLabels,
) {
  if (method === "keyless") return "Connect without a credential";
  if (method === "api_key") return "Use an API key over HTTPS";
  if (id === "openrouter") return "Authorize a new key on OpenRouter";
  if (id === "gemini") return "Sign in with Google using your Cloud project";
  if (id === "xai") return "Use your Grok subscription";
  return "Use your ChatGPT subscription";
}

export function ProviderAccounts({
  data,
  group,
  actions,
}: {
  data: WorkspaceInfo;
  group: Group;
  actions: (account: Connection) => ReactNode;
}) {
  const { id, accounts, choice } = group;
  const catalog = choice && !id.startsWith("custom-");
  const pool = (c: Connection) =>
    Object.entries(data.pools).find(([, members]) =>
      members.includes(c.name),
    )?.[0];
  return (
    <>
      <DetailHeader
        title={group.name}
        icon={<ProviderIcon id={id} />}
        back={{ href: base, label: "Provider accounts" }}
        actions={<ProviderActions group={group} />}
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
              <p className="detail-note">
                Add an account to use {group.name} models in this workspace.
              </p>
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
                ...(accounts.some(pool)
                  ? [
                      {
                        label: "Pool",
                        value: (c: Connection) => pool(c) ?? "—",
                        render: (c: Connection) =>
                          pool(c) ? (
                            <Link href={"/pools/" + pool(c)}>{pool(c)}</Link>
                          ) : (
                            "—"
                          ),
                      },
                    ]
                  : []),
                { label: "Actions", rowAction: true, render: actions },
              ]}
            />
          )}
        </DetailSection>
        {accounts.length ? (
          <ProviderModels accounts={accounts} data={data} />
        ) : catalog && !choice.local ? (
          <PublishedModels data={data} provider={id} />
        ) : null}
      </div>
    </>
  );
}
