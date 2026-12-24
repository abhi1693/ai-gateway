"use client";

import { visit } from "@/lib/navigation";
import { DetailHeader } from "@/ui/templates/detail";
import { Button } from "@/ui/atoms";
import { ProviderIcon } from "./provider-icon";
import { ProviderForm } from "./provider-form";
import { useState, useRef } from "react";
import { ArrowRight, KeyRound, Link2 } from "lucide-react";
import { SubscriptionForm } from "./subscription-form";
import type { Context } from "@/components/workspace/context";
import type {
  ProviderChoice,
  ProviderChoiceMethodsItem as Method,
} from "@/lib/api/generated";
import { ProviderDirectory } from "./provider-directory";
import {
  authMethods,
  authLabel,
  methodDescription,
  groupHref,
} from "./directory";

type Selection = {
  provider: ProviderChoice;
  method?: Method;
  editing?: string;
};

export function Connect({
  ctx,
  initial,
}: Readonly<{
  ctx: Context;
  initial?: Selection;
}>) {
  const { data, busy } = ctx;
  const [selected, setSelected] = useState<Selection | undefined>(initial);
  const [locked, setLocked] = useState(false);

  const heading = useRef<HTMLHeadingElement>(null);
  const chooser = useRef<HTMLHeadingElement>(null);
  function change(next?: Selection) {
    setSelected(next);
    requestAnimationFrame(() => {
      (next ? heading : chooser).current?.focus();
    });
  }
  const { provider, editing } = selected ?? {};
  const methods = provider ? authMethods(provider) : [];
  const method =
    selected?.method ?? (methods.length === 1 ? methods[0] : undefined);
  const used = new Set([
    ...Object.keys(data.providers),
    ...data.subscriptions,
    ...data.managed_accounts,
  ]);
  const base = provider?.id ?? "";
  let suggestion = base;
  let suffix = 2;
  while (used.has(suggestion)) {
    suggestion = base + "-" + suffix;
    suffix++;
  }
  const connectionPrefix =
    method === "oauth" && provider?.id === "openai" ? "codex-" : "provider-";
  const backLabel = (name: string) => {
    if (method && methods.length > 1) return "Back";
    return initial ? name + " accounts" : "Providers";
  };
  return (
    <>
      {!provider ? (
        <section className="catalog">
          <DetailHeader
            heading={chooser}
            title="Choose a provider"
            back={{
              href: "/providers/connections",
              label: "Provider accounts",
            }}
          />
          <ProviderDirectory
            data={data}
            choose={(item) => change({ provider: item })}
          />
        </section>
      ) : (
        <>
          <DetailHeader
            heading={heading}
            icon={<ProviderIcon id={provider.icon ?? provider.id} />}
            title={
              editing ? "Edit " + editing : "Add " + provider.name + " account"
            }
            back={
              editing
                ? {
                    href:
                      "/providers/connections/" + connectionPrefix + editing,
                    label: editing,
                  }
                : {
                    label: backLabel(provider.name),
                    disabled: locked || busy,
                    onClick: () => {
                      if (method && methods.length > 1)
                        return change({ provider });
                      if (initial) return visit(groupHref(provider.id));
                      return change();
                    },
                  }
            }
          >
            {editing && <span>{provider.name}</span>}
            {method &&
              (methods.length > 1 || (editing && method === "oauth")) && (
                <span>{authLabel(provider, method)}</span>
              )}
          </DetailHeader>
          {!editing && provider.profile && (
            <p className="detail-note">{provider.profile.description}</p>
          )}
          <section className={method ? "connect-full" : "connect-panel"}>
            {!method && (
              <>
                <p>How would you like to connect?</p>
                <div className="methods">
                  {methods.map((m) => (
                    <Button
                      key={m}
                      onClick={() => change({ provider, method: m })}
                    >
                      {m === "api_key" ? <KeyRound /> : <Link2 />}
                      <span className="provider-label">
                        {authLabel(provider, m)}
                        <small>{methodDescription(provider, m)}</small>
                      </span>
                      <ArrowRight />
                    </Button>
                  ))}
                </div>
              </>
            )}
            {method === "oauth" && (
              <SubscriptionForm
                key={provider.id + ":" + (editing ?? "new")}
                provider={provider.id}
                {...ctx}
                reconnect={editing}
                initialName={suggestion}
                onLock={setLocked}
              />
            )}
            {method && method !== "oauth" && (
              <ProviderForm
                key={provider.id + "-" + (editing ?? "new")}
                ctx={ctx}
                provider={provider}
                editing={editing}
                suggestion={suggestion}
              />
            )}
          </section>
        </>
      )}
    </>
  );
}
