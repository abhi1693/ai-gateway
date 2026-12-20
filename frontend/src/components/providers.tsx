"use client";
import { visit, replacePage, scopedHref, localPage } from "@/lib/navigation";
import { requestLink } from "./monitoring/links";
import { NewJob } from "./jobs/links";
import { Button, Link, Input, Label } from "@/ui/atoms";

import {
  ProviderIcon,
  getConnections,
  source,
  subscription,
  href,
  type Connection,
} from "./connections";
import { Field } from "@/ui/molecules/fields";
import { ConnectionUsage } from "./usage";
import { Features } from "./features";
import { useState, useRef, useEffect } from "react";
import { ArrowLeft, ArrowRight, KeyRound, Link2 } from "lucide-react";
import {
  Confirm,
  Edit,
  Facts,
  Missing,
  recordId,
  type View,
} from "./resources";
import { SubscriptionForm } from "@/components/subscriptions";
import { Workspace, Panel, type Context } from "@/components/workspace";
import {
  useRenameConnection,
  useSetVideoGeneration,
  useCreateProvider,
  useUpdateProvider,
  useDeleteProvider,
  useDisconnectSubscription,
  type ProviderChoice,
  type ProviderChoiceMethodsItem as Method,
} from "@/lib/api/generated";

import {
  ProviderDirectory,
  ProviderAccounts,
  ProviderActions,
  methodDescription,
  providerGroups,
  groupHref,
  methodLabels as labels,
} from "./provider-directory";
type Selection = {
  provider: ProviderChoice;
  method?: Method;
  editing?: string;
};

function Connect({
  ctx,
  initial,
  onLock,
}: {
  ctx: Context;
  initial?: Selection;
  onLock?: (locked: boolean) => void;
}) {
  const { data, run, busy, options } = ctx;
  const create = useCreateProvider({ request: options });
  const update = useUpdateProvider({ request: options });
  const [selected, select] = useState<Selection | undefined>(initial);
  const [locked, lock] = useState(false);

  const heading = useRef<HTMLHeadingElement>(null);
  const chooser = useRef<HTMLHeadingElement>(null);
  function change(next?: Selection) {
    setUrlInput(undefined);
    select(next);
    requestAnimationFrame(() => {
      (next ? heading : chooser).current?.focus();
    });
  }
  const { provider, method, editing } = selected ?? {};
  const current =
    editing && method !== "oauth" ? data.providers[editing] : undefined;

  const fixedUrl = !provider?.local;
  const [urlInput, setUrlInput] = useState<string>();
  const endpoint = fixedUrl
    ? (provider?.base_url ?? "")
    : (urlInput ?? current?.base_url ?? provider.base_url ?? "");
  const changed =
    !!current &&
    endpoint.trim().replace(/\/+$/, "") !==
      current.base_url.replace(/\/+$/, "");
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
          <h2 ref={chooser} tabIndex={-1}>
            Choose a provider
          </h2>
          <ProviderDirectory
            data={data}
            choose={(item) =>
              change({
                provider: item,
                method: item.methods.length === 1 ? item.methods[0] : undefined,
              })
            }
          />
        </section>
      ) : (
        <section className="panel connect-panel">
          {!editing && (
            <Button
              className="back"
              disabled={locked || busy}
              onClick={() =>
                initial
                  ? visit(groupHref(provider.id))
                  : change(
                      method && !editing && provider.methods.length > 1
                        ? { provider }
                        : undefined,
                    )
              }
            >
              <ArrowLeft />
              Back
            </Button>
          )}
          <h2 ref={heading} tabIndex={-1}>
            <ProviderIcon id={provider.id} />
            {editing
              ? method === "oauth"
                ? "Reconnect "
                : "Edit "
              : "Connect "}
            {provider.name}
          </h2>
          {!method ? (
            <>
              <p>How would you like to connect?</p>
              <div className="methods">
                {provider.methods.map((m) => (
                  <Button
                    key={m}
                    onClick={() => change({ provider, method: m })}
                  >
                    {m === "api_key" ? <KeyRound /> : <Link2 />}
                    <span className="provider-label">
                      {labels[m]}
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
              onLock={onLock ?? lock}
            />
          ) : (
            <form
              key={provider.id + "-" + method + "-" + editing}
              onSubmit={(e) => {
                e.preventDefault();
                const form = e.currentTarget;
                const fields = new FormData(form);
                const name = String(fields.get("name"));
                const key = String(fields.get("key") ?? "").trim();
                const body = {
                  provider_id: provider.id,
                  base_url: fixedUrl ? undefined : endpoint.trim(),
                  method,
                  api_key: key || undefined,
                  concurrency: Number(fields.get("limit")),
                };
                void run(
                  async () => {
                    const mutation = editing ? update : create;
                    try {
                      await mutation.mutateAsync({ name, data: body });
                    } finally {
                      mutation.reset();
                    }
                    form.reset();
                    visit("/providers/connections/provider-" + name);
                  },
                  editing ? "Provider account updated." : "Provider connected.",
                );
              }}
            >
              <Field label="Account name">
                {(props) => (
                  <Input
                    {...props}
                    required
                    name="name"
                    defaultValue={editing ?? suggestion}
                    readOnly={!!editing}
                    maxLength={48}
                    pattern="[a-zA-Z0-9_\-]+"
                  />
                )}
              </Field>
              <Label className="wide">
                API base URL
                <Input
                  type="url"
                  required={!fixedUrl}
                  readOnly={fixedUrl}
                  name="base_url"
                  value={endpoint}
                  onChange={
                    fixedUrl ? undefined : (e) => setUrlInput(e.target.value)
                  }
                  autoComplete="off"
                  spellCheck={false}
                  maxLength={2048}
                  placeholder={
                    method === "api_key"
                      ? "https://inference.example.com/v1"
                      : "http://ollama:11434/v1"
                  }
                />
                <small>
                  {fixedUrl ? (
                    "The provider catalog sets this URL."
                  ) : (
                    <>
                      Enter a base URL the router can reach, without /models or
                      /chat/completions. Private hosts require operator
                      approval.{" "}
                      {method === "api_key" && "API keys require HTTPS."}
                    </>
                  )}
                </small>
              </Label>
              {method === "api_key" && (
                <Label>
                  API key
                  <Input
                    key={endpoint}
                    required={!current?.has_key || changed}
                    type="password"
                    name="key"
                    autoComplete="new-password"
                    placeholder={
                      current?.has_key && !changed
                        ? "Leave blank to keep your key"
                        : "Paste your API key"
                    }
                  />
                </Label>
              )}
              {changed && current?.has_key && (
                <small className="wide">
                  Enter a new key for this URL. The saved key stays bound to the
                  previous URL until you save.
                </small>
              )}
              <details className="wide">
                <summary>Advanced settings</summary>
                <Label>
                  Concurrent requests
                  <Input
                    type="number"
                    name="limit"
                    min={1}
                    max={256}
                    required
                    defaultValue={current?.concurrency ?? 8}
                  />
                </Label>
              </details>
              <div className="actions wide">
                <Button type="submit" variant="primary" disabled={busy}>
                  {editing ? "Save changes" : "Connect " + provider.name}
                </Button>
              </div>
            </form>
          )}
        </section>
      )}
    </>
  );
}

function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, options, busy, run } = ctx;

  const remove = useDeleteProvider({ request: options });
  const disconnect = useDisconnectSubscription({ request: options });
  const rename = useRenameConnection({ request: options });
  const videos = useSetVideoGeneration({ request: options });
  const [locked, lock] = useState(false);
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
          <NewJob target={"provider/" + c.name} />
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
          <ProviderDirectory data={data} />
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
      <section className="panel">
        <div className="record-head">
          <Link className="identity" href={groupHref(c.id)}>
            <ProviderIcon id={c.id} />
            {c.brand}
          </Link>
          {actions(c)}
        </div>
        <div className="job-actions">
          <Link href={requestLink({ connection: c.name })}>View requests</Link>
          <Link href={"/models?provider=" + route}>View models</Link>
        </div>
        <ConnectionUsage name={c.name} />
        <Facts
          items={[
            ["Authentication", c.auth],
            ...(details
              ? [["API base URL", details.base_url] as [string, string]]
              : []),
            ["X-AI-Provider", <code key="id">{route}</code>],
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
        <Features ctx={ctx} name={route} />
      </section>
    );
  }
  if (c.kind === "managed") return <Features ctx={ctx} name={c.name} edit />;
  return (
    <>
      <Features ctx={ctx} name={c.name} edit />
      {details?.video_generation != null && (
        <Panel title="Video generation">
          <p>
            {c.id === "openai"
              ? "For video requests, compatible models such as GPT-6.3 Astra can create an animation in an OpenAI-hosted container. OpenAI bills for the model and container. Ordinary chat stays unchanged."
              : "Include OpenRouter’s text-to-video models in this provider account. Generating a video can incur charges. These models require explicit video output and can’t be used with token budgets."}
          </p>
          <form
            key={String(details.video_generation)}
            onSubmit={(e) => {
              e.preventDefault();
              const enabled = new FormData(e.currentTarget).has("enabled");
              if (enabled === details.video_generation) return;
              void run(
                () =>
                  videos.mutateAsync({
                    name: c.name,
                    data: { revision: data.revision, enabled },
                  }),
                enabled
                  ? "Video generation enabled."
                  : "Video generation disabled.",
              );
            }}
          >
            <Label className="check wide">
              <Input
                type="checkbox"
                name="enabled"
                disabled={busy || locked}
                defaultChecked={details.video_generation}
              />
              {c.id === "openai"
                ? "Enable OpenAI-hosted video"
                : "Enable text-to-video models"}
            </Label>
            <div className="actions wide">
              <Button variant="primary" disabled={locked || busy}>
                Save video settings
              </Button>
            </div>
          </form>
        </Panel>
      )}
      <Panel title="Account name">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const name = String(new FormData(e.currentTarget).get("name"));
            if (name === c.name) return;
            void run(async () => {
              await rename.mutateAsync({
                name: c.name,
                data: {
                  name,
                  subscription: subscription(c),
                  revision: data.revision,
                },
              });
              replacePage(href({ ...c, name }));
            }, "Provider account renamed.");
          }}
        >
          <Label>
            Name
            <Input
              required
              name="name"
              disabled={locked || busy}
              defaultValue={c.name}
              pattern="[a-zA-Z0-9_\-]+"
              maxLength={48}
            />
          </Label>
          <div className="actions">
            <Link href={href(c)} variant="secondary">
              Cancel
            </Link>
            <Button variant="primary" disabled={locked || busy}>
              Rename
            </Button>
          </div>
          {details && (
            <small className="wide">
              Update clients that send X-AI-Provider: {c.name} after renaming.
            </small>
          )}
        </form>
      </Panel>
      {choice && choice.methods.includes(c.kind) ? (
        <Connect
          ctx={ctx}
          initial={{ provider: choice, method: c.kind, editing: c.name }}
          onLock={lock}
        />
      ) : (
        <p>Account settings are unavailable for this provider.</p>
      )}
    </>
  );
}
export function Providers({ view }: { view: View }) {
  const pages = {
    list: (data: Context["data"]) => {
      const id = new URLSearchParams(location.search).get("provider");
      const group = id && providerGroups(data).find((group) => group.id === id);
      return group
        ? {
            title: group.name,
            icon: <ProviderIcon id={group.id} />,
            action: (
              <div className="catalog-account-actions">
                {group.choice && !group.id.startsWith("custom-") && (
                  <Link href={"/providers/" + group.id}>Provider catalog</Link>
                )}
                <ProviderActions group={group} />
              </div>
            ),
          }
        : "Provider accounts";
    },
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
    <Workspace
      title="Provider accounts"
      page={pages[view]}
      action={
        view === "list" ? (
          <Link variant="secondary" href="/providers">
            Provider catalog
          </Link>
        ) : undefined
      }
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
