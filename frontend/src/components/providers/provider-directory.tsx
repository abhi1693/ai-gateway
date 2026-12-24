"use client";

import { useState } from "react";
import { ChevronRight } from "lucide-react";
import type { ProviderChoice, WorkspaceInfo } from "@/lib/api/generated";
import { Button, Link, Badge } from "@/ui/atoms";
import { SearchField } from "@/ui/molecules/fields";
import { kinds } from "@/components/registry/catalog";
import { ProviderIcon } from "./provider-icon";
import { authMethods, authLabel, groupHref, providerGroups } from "./directory";

export function ProviderDirectory({
  data,
  choose,
}: Readonly<{
  data: WorkspaceInfo;
  choose?: (choice: ProviderChoice) => void;
}>) {
  const [search, setSearch] = useState("");
  const needle = search.trim().toLowerCase();
  const visible = providerGroups(data).filter(
    (group) =>
      (!choose || group.choice?.methods.length) &&
      [
        group.name,
        group.id,
        group.choice?.profile?.description ?? "",
        ...group.accounts.map((a) => a.name),
      ].some((x) => x.toLowerCase().includes(needle)),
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
      {!visible.length && (
        <output className="status-block">No matching providers.</output>
      )}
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
                  function accountSummary() {
                    if (!choose && accounts.length)
                      return accounts.map((a) => a.name).join(", ");
                    return choice
                      ? authMethods(choice)
                          .map((m) => authLabel(choice, m))
                          .join(" · ") || "Managed by operator"
                      : "Managed by operator";
                  }
                  const row = (
                    <>
                      <ProviderIcon id={choice?.icon ?? id} />
                      <span className="directory-name">
                        {name}
                        {choice?.profile && (
                          <small>{kinds[choice.profile.kind]}</small>
                        )}
                      </span>
                      <span className="directory-methods">
                        {accountSummary()}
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
