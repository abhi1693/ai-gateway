"use client";

import { useState } from "react";
import { ProviderIcon } from "@/features/providers/provider-icon";
import { authLabel, authMethods } from "@/features/providers/directory";
import { ArrowRight, ChevronRight } from "lucide-react";
import { Icon, Link, Button } from "@/ui/atoms";

import { SearchField } from "@/ui/molecules/fields";
import type { WorkspaceInfo } from "@/lib/api/generated";
import type { Context } from "./context";

import { SetupFrame } from "./setup-frame";
import { Connect } from "../providers/connect";
import { setupPath } from "./setup-path";

function ProviderStart({ data }: Readonly<{ data: WorkspaceInfo }>) {
  const [all, setAll] = useState(false);
  const [search, setSearch] = useState("");
  const available = data.provider_catalog.filter((p) => p.methods.length);
  const needle = search.trim().toLowerCase();
  const matches = available.filter((p) =>
    [p.name, p.id, p.local ? "self-hosted" : ""].some((term) =>
      term.toLowerCase().includes(needle),
    ),
  );
  const choices = needle || all ? matches : matches.slice(0, 6);
  if (!available.length)
    return (
      <>
        <h1>Choose a provider</h1>
        <output>No providers are available for this workspace.</output>
      </>
    );
  return (
    <>
      <h1>Choose a provider</h1>
      <p>
        Connect an existing account or a self-hosted endpoint. Your provider
        bills you directly for paid requests.
      </p>
      <SearchField
        label="Search providers"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
      />
      {choices.length ? (
        <div className="setup-providers">
          {choices.map((provider) => (
            <Link
              key={provider.id}
              href={setupPath + "?provider=" + encodeURIComponent(provider.id)}
            >
              <ProviderIcon id={provider.icon ?? provider.id} />
              <span>
                {provider.name}
                <small>
                  {authMethods(provider)
                    .map((method) => authLabel(provider, method))
                    .join(" · ")}
                </small>
              </span>
              <Icon icon={ChevronRight} />
            </Link>
          ))}
        </div>
      ) : (
        <output>No matching providers.</output>
      )}
      {!needle && !all && matches.length > choices.length && (
        <Button className="setup-browse" onClick={() => setAll(true)}>
          Browse all providers <Icon icon={ArrowRight} />
        </Button>
      )}
    </>
  );
}

export function Setup({ ctx }: Readonly<{ ctx: Context }>) {
  const { data } = ctx;
  const params = new URLSearchParams(location.search);
  const provider = data.provider_catalog.find(
    (p) => p.id === params.get("provider") && p.methods.length,
  );
  return (
    <SetupFrame step="provider">
      {provider ? (
        <div className="setup-connect">
          <Connect ctx={ctx} initial={{ provider }} />
        </div>
      ) : (
        <div className="setup-task">
          {params.has("failed") && (
            <p role="alert">
              Authorization failed or was cancelled. Choose a provider to try
              again.
            </p>
          )}
          <ProviderStart data={data} />
        </div>
      )}
    </SetupFrame>
  );
}
