"use client";
import { Summary as CostSummary } from "./costs/shared";
import { visit, replacePage, scopedHref, localPage } from "@/lib/navigation";
import { DetailHeader, DetailList, DetailSection } from "@/ui/templates/detail";
import { OpenPlayground } from "./playground/links";
import { Button, Link } from "@/ui/atoms";

import {
  ProviderIcon,
  getConnections,
  source,
  subscription,
  href,
  type Connection,
} from "./connections";
import { PageHeader } from "@/ui/templates/workspace-layout";
import { ProviderForm, SavedConnectionCheck } from "./provider-form";
import { ProviderModels } from "./provider-models";
import { CopyField } from "@/ui/molecules/fields";
import { ConnectionUsage } from "./usage";
import { Features } from "./features";
import { useState, useRef, useEffect } from "react";
import { ArrowRight, KeyRound, Link2, Plug } from "lucide-react";
import { Confirm, Edit, Missing, recordId, type View } from "./resources";
import { SubscriptionForm } from "@/components/subscriptions";
import { Workspace, type Context } from "@/components/workspace";
import {
  useDeleteProvider,
  useDisconnectSubscription,
  type ProviderChoice,
  type ProviderChoiceMethodsItem as Method,
} from "@/lib/api/generated";

import {
  ProviderDirectory,
  ProviderAccounts,
  authMethods,
  authLabel,
  methodDescription,
  providerGroups,
  groupHref,
} from "./provider-directory";
type Selection = {
  provider: ProviderChoice;
  method?: Method;
  editing?: string;
};

function Connect({ ctx, initial }: { ctx: Context; initial?: Selection }) {
  const { data, busy } = ctx;
  const [selected, select] = useState<Selection | undefined>(initial);
  const [locked, lock] = useState(false);

  const heading = useRef<HTMLHeadingElement>(null);
  const chooser = useRef<HTMLHeadingElement>(null);
  function change(next?: Selection) {
    select(next);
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
  for (let i = 2; used.has(suggestion); i++) suggestion = base + "-" + i;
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
            icon={<ProviderIcon id={provider.id} />}
            title={
              editing ? "Edit " + editing : "Add " + provider.name + " account"
            }
            back={
              editing
                ? {
                    href:
                      "/providers/connections/" +
                      (method === "oauth" && provider.id === "openai"
                        ? "codex-"
                        : "provider-") +
                      editing,
                    label: editing,
                  }
                : {
                    label:
                      method && methods.length > 1
                        ? "Back"
                        : initial
                          ? provider.name + " accounts"
                          : "Providers",
                    disabled: locked || busy,
                    onClick: () =>
                      method && methods.length > 1
                        ? change({ provider })
                        : initial
                          ? visit(groupHref(provider.id))
                          : change(),
                  }
            }
          >
            {editing && <span>{provider.name}</span>}
            {method &&
              (methods.length > 1 || (editing && method === "oauth")) && (
                <span>{authLabel(provider, method)}</span>
              )}
          </DetailHeader>
          <section className={method ? "connect-full" : "connect-panel"}>
            {!method ? (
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
                        <small>{methodDescription(provider.id, m)}</small>
                      </span>
                      <ArrowRight />
                    </Button>
                  ))}
                </div>
              </>
            ) : method === "oauth" ? (
              <SubscriptionForm
                key={provider.id + ":" + (editing ?? "new")}
                provider={provider.id}
                {...ctx}
                reconnect={editing}
                initialName={suggestion}
                onLock={lock}
              />
            ) : (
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

function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, options, busy, run } = ctx;

  const remove = useDeleteProvider({ request: options });
  const disconnect = useDisconnectSubscription({ request: options });
  const [failed, setFailed] = useState("");
  useEffect(() => {
    if (view !== "list") return;
    const error = new URLSearchParams(location.search).get("oauth");
    if (error === "failed" || error === "openrouter_failed") {
      setFailed(
        error === "failed"
          ? "Google authorization failed or was cancelled. Check your Cloud project and try again."
          : "OpenRouter authorization failed or was cancelled. Start again to connect your account.",
      );
      history.replaceState(null, "", scopedHref("/providers/connections"));
    }
  }, [view]);
  const connections = getConnections(data);
  const params = new URLSearchParams(location.search);
  const group = params.has("provider")
    ? providerGroups(data).find((p) => p.id === params.get("provider"))
    : undefined;
  function actions(c: Connection, compact = false) {
    return (
      <div className="actions">
        {!compact && c.id !== "typesafe" && (
          <OpenPlayground variant="primary" target={"provider/" + c.name} />
        )}
        <Edit href={href(c)} name={c.name} compact={compact} />
        {c.kind !== "managed" && (
          <Confirm
            label="Disconnect"
            title={"Disconnect " + c.name + "?"}
            compact={compact}
            busy={busy}
            action={() =>
              run(async () => {
                await (subscription(c) ? disconnect : remove).mutateAsync({
                  name: c.name,
                });
                if (!compact) replacePage(groupHref(c.id));
              }, "Provider account removed.")
            }
          >
            {subscription(c)
              ? "This removes the saved ChatGPT login and stops active requests."
              : "This removes the provider account, its stored credentials and its model rules."}{" "}
            Applications using this provider account will lose access.
          </Confirm>
        )}
      </div>
    );
  }
  if (view === "add") {
    const choice = group?.choice;
    const method = choice?.methods.find((m) => m === params.get("method"));
    return (
      <Connect
        ctx={ctx}
        initial={choice ? { provider: choice, method } : undefined}
      />
    );
  }
  if (view === "list")
    return (
      <>
        {failed && <p role="alert">{failed}</p>}
        {group ? (
          <ProviderAccounts
            group={group}
            data={data}
            actions={(c) => actions(c, true)}
          />
        ) : (
          <>
            <PageHeader
              title="Provider accounts"
              action={
                <Link variant="secondary" href="/providers">
                  Provider catalog
                </Link>
              }
            />
            <ProviderDirectory data={data} />
          </>
        )}
      </>
    );
  const c = connections.find(
    (c) => href(c) === "/providers/connections/" + recordId(),
  );
  if (!c) return <Missing href="/providers/connections" />;
  const choice = data.provider_catalog.find((p) => p.id === c.id);
  const details = source(c) === "provider" ? data.providers[c.name] : undefined;
  if (view === "detail") {
    const route = c.name;
    const group = Object.entries(data.pools).find(([, members]) =>
      members.includes(route),
    )?.[0];
    const projects = Object.keys(data.projects).filter(
      (n) =>
        data.projects[n].includes(details ? route : "codex") &&
        (!data.pins[n] || details || data.pins[n] === c.name),
    );
    return (
      <>
        <DetailHeader
          title={c.name}
          icon={<ProviderIcon id={c.id} />}
          back={{ href: groupHref(c.id), label: c.brand + " accounts" }}
          actions={actions(c)}
        >
          <span>{c.brand}</span>
          <span>{c.auth}</span>
        </DetailHeader>
        {data.connection_ids?.[route] && (
          <CostSummary
            showTop
            filters={{ connection: data.connection_ids[route], group: "model" }}
          />
        )}
        <div className="detail-layout">
          <div className="detail-stack">
            <ConnectionUsage name={route} />
            <ProviderModels accounts={[c]} data={data} individual />
          </div>
          <div className="detail-stack">
            <DetailSection title="Connection settings" icon={Plug}>
              <DetailList
                items={[
                  ...(details
                    ? [
                        [
                          "API base URL",
                          <CopyField
                            inline
                            key="url"
                            label="API base URL"
                            value={details.base_url}
                          />,
                        ] as [string, React.ReactNode],
                      ]
                    : []),
                  [
                    "X-AI-Provider",
                    <CopyField
                      inline
                      key="id"
                      label="X-AI-Provider"
                      value={route}
                    />,
                  ],
                  [
                    "Pool",
                    group ? (
                      <Link key="group" href={"/pools/" + group}>
                        {group}
                      </Link>
                    ) : (
                      "None"
                    ),
                  ],
                  [
                    "Concurrent requests",
                    details?.concurrency ?? "Managed by worker",
                  ],
                  ["Named projects", projects.join(", ") || "None"],
                  ["Disabled models", data.disabled[route]?.length ?? 0],
                  ...(details?.video_generation != null
                    ? [
                        [
                          "Video generation",
                          details.video_generation ? "Enabled" : "Disabled",
                        ] as [string, string],
                      ]
                    : []),
                ]}
              />
              <SavedConnectionCheck ctx={ctx} account={c.name} />
            </DetailSection>
            <Features ctx={ctx} name={route} />
          </div>
        </div>
      </>
    );
  }
  if (c.kind === "managed")
    return (
      <>
        <DetailHeader
          back={{ href: href(c), label: c.name }}
          title={"Edit " + c.name}
          icon={<ProviderIcon id={c.id} />}
        />
        <SavedConnectionCheck ctx={ctx} account={c.name} />
        <Features ctx={ctx} name={c.name} edit />
      </>
    );
  return choice && choice.methods.includes(c.kind) ? (
    <Connect
      ctx={ctx}
      initial={{ provider: choice, method: c.kind, editing: c.name }}
    />
  ) : (
    <p>Account settings are unavailable for this provider.</p>
  );
}
export function Providers({ view }: { view: View }) {
  const pages = {
    list: (data: Context["data"]) =>
      providerGroups(data).find(
        (g) => g.id === new URLSearchParams(location.search).get("provider"),
      )?.name ?? "Provider accounts",
    add: "Add account",
    edit: (data: Context["data"]) => {
      const c = getConnections(data).find(
        (c) => href(c) + "/edit" === localPage(),
      );
      return c ? "Edit " + c.name : "Edit account";
    },
    detail: (data: Context["data"]) =>
      getConnections(data).find((c) => href(c) === localPage())?.name ??
      "Account details",
  };
  return (
    <Workspace title="Provider accounts" page={pages[view]} customHeader>
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
