"use client";
import { requestLink } from "./monitoring/links";
import { NewJob } from "./jobs/links";
import { Button, Link, Input, Select, Label } from "@/ui/atoms";

import {
  ProviderIcon,
  getConnections,
  source,
  subscription,
  href,
  type Connection,
} from "./connections";
import { Field, SearchField } from "@/ui/molecules/fields";
import { ConnectionUsage } from "./usage";
import { Features } from "./features";
import { useState, useRef, useEffect } from "react";
import { ArrowLeft, ArrowRight, KeyRound, Link2 } from "lucide-react";
import {
  Table,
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

const labels = { oauth: "OAuth", api_key: "API key", keyless: "No key" };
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
  const [search, setSearch] = useState("");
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

  const initialUrl = current?.base_url ?? provider?.base_url ?? "";
  const [urlInput, setUrlInput] = useState<string>();
  const endpoint = urlInput ?? initialUrl;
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
          <SearchField
            label="Search providers"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {!data.provider_catalog.some((p) =>
            p.name.toLowerCase().includes(search.toLowerCase()),
          ) && <p>No matching providers.</p>}
          {[false, true].map((local) => {
            const choices = data.provider_catalog.filter(
              (p) =>
                !!p.local === local &&
                p.name.toLowerCase().includes(search.toLowerCase()),
            );
            if (!choices.length) return null;
            return (
              <div key={String(local)}>
                {data.provider_catalog.some((p) => p.local) && (
                  <h3 className="eyebrow">
                    {local ? "Self-hosted" : "Hosted providers"}
                  </h3>
                )}
                <div className="provider-grid">
                  {choices.map((item) => (
                    <Button
                      type="button"
                      key={item.id}
                      onClick={() =>
                        change({
                          provider: item,
                          method:
                            item.methods.length === 1
                              ? item.methods[0]
                              : undefined,
                        })
                      }
                    >
                      <ProviderIcon id={item.id} />
                      <span className="provider-label">
                        {item.name}
                        <small>
                          {item.id === "typesafe" && "Jev decisions · "}
                          {item.methods.map((m) => labels[m]).join(" or ")}
                        </small>
                      </span>
                      <ArrowRight />
                    </Button>
                  ))}
                </div>
              </div>
            );
          })}
        </section>
      ) : (
        <section className="panel connect-panel">
          {!editing && (
            <Button
              className="back"
              disabled={locked || busy}
              onClick={() =>
                change(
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
                      <small>
                        {m === "oauth"
                          ? provider.id === "openrouter"
                            ? "Authorize a new key on OpenRouter"
                            : provider.id === "gemini"
                              ? "Sign in with Google using your Cloud project"
                              : provider.id === "xai"
                                ? "Use your Grok subscription"
                                : "Use your ChatGPT subscription"
                          : m === "api_key"
                            ? "Use an API key over HTTPS"
                            : "Connect without a credential"}
                      </small>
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
                  base_url: endpoint.trim(),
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
                    location.assign("/providers/connections/provider-" + name);
                  },
                  editing ? "Connection updated." : "Provider connected.",
                );
              }}
            >
              <Field label="Connection name">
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
                  required
                  name="base_url"
                  value={endpoint}
                  onChange={(e) => setUrlInput(e.target.value)}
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
                  Enter the base path reachable from the router, without /models
                  or{" "}
                  {provider.id === "typesafe"
                    ? "/systemone"
                    : "/chat/completions"}
                  . Private hosts must be approved by the operator.{" "}
                  {method === "api_key" && "API keys require HTTPS."}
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
      history.replaceState(null, "", "/providers/connections");
    }
  }, [view]);
  const connections = getConnections(data);
  const [filter, setFilter] = useState(() => {
    const id = new URLSearchParams(location.search).get("provider");
    return id && connections.some((c) => c.id === id) ? id : "";
  });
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
                if (!compact) location.replace("/providers/connections");
              }, "Connection removed.")
            }
          >
            {subscription(c)
              ? "This removes the saved ChatGPT login and stops active requests."
              : "This removes the connection, its stored credentials and its model rules."}{" "}
            Applications using this connection will lose access.
          </Confirm>
        )}
      </div>
    );
  }
  if (view === "add") return <Connect ctx={ctx} />;
  if (view === "list")
    return (
      <>
        {failed && <p role="alert">{failed}</p>}
        <Table
          rows={connections.filter((c) => !filter || c.id === filter)}
          tools={
            <Select
              aria-label="Filter by provider"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                history.replaceState(
                  null,
                  "",
                  location.pathname +
                    (e.target.value
                      ? "?provider=" + encodeURIComponent(e.target.value)
                      : ""),
                );
              }}
            >
              <option value="">All providers</option>
              {Array.from(new Map(connections.map((c) => [c.id, c.brand]))).map(
                ([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ),
              )}
            </Select>
          }
          label="connections"
          add="Add connection"
          href="/providers/connections"

          empty={
            filter
              ? "No matching connections."
              : "Connect a provider account or add a self-hosted endpoint."
          }
          columns={[
            {
              label: "Connection",
              value: (c) => c.name,
              render: (c) => (
                <Link className="identity" href={href(c)}>
                  <ProviderIcon id={c.id} />
                  {c.name}
                </Link>
              ),
            },
            { label: "Provider", value: (c) => c.brand },
            { label: "Authentication", value: (c) => c.auth },
            {
              label: "Pool",
              value: (c) =>
                Object.entries(data.pools).find(([, group]) =>
                  group.includes(c.name),
                )?.[0] ?? "—",
            },
            { label: "Actions", render: (c) => actions(c, true) },
          ]}
        />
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
          <span className="identity">
            <ProviderIcon id={c.id} />
            {c.brand}
          </span>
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
              : "Include OpenRouter’s text-to-video models in this connection. Generating a video can incur charges. These models require explicit video output and can’t be used with token budgets."}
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
      <Panel title="Connection name">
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
              location.replace(href({ ...c, name }));
            }, "Connection renamed.");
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
        <p>Connection settings are unavailable for this provider.</p>
      )}
    </>
  );
}
export function Providers({ view }: { view: View }) {
  const pages = {
    list: undefined,
    add: "Add connection",
    edit: (data: Context["data"]) => {
      const c = getConnections(data).find(
        (c) => href(c) + "/edit" === location.pathname,
      );
      return c ? "Edit " + c.name : "Edit connection";
    },
    detail: (data: Context["data"]) =>
      getConnections(data).find((c) => href(c) === location.pathname)?.name ??
      "Connection details",
  };
  return (
    <Workspace title="Connections" page={pages[view]}>
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
