"use client";
import { ConnectionUsage } from "./usage";
import { Features } from "./features";
import { useState, useRef, useEffect } from "react";
import { ArrowLeft, ArrowRight, Server, KeyRound, Link2 } from "lucide-react";
import deepseek from "@lobehub/icons-static-svg/icons/deepseek-color.svg";
import groq from "@lobehub/icons-static-svg/icons/groq.svg";
import mistral from "@lobehub/icons-static-svg/icons/mistral-color.svg";
import openrouter from "@lobehub/icons-static-svg/icons/openrouter-color.svg";
import fireworks from "@lobehub/icons-static-svg/icons/fireworks-color.svg";
import together from "@lobehub/icons-static-svg/icons/together-color.svg";
import ollama from "@lobehub/icons-static-svg/icons/ollama.svg";
import vllm from "@lobehub/icons-static-svg/icons/vllm-color.svg";
import lmstudio from "@lobehub/icons-static-svg/icons/lmstudio.svg";
import openai from "@lobehub/icons-static-svg/icons/openai.svg";
import gemini from "@lobehub/icons-static-svg/icons/gemini-color.svg";
import xai from "@lobehub/icons-static-svg/icons/xai.svg";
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
  useCreateProvider,
  useUpdateProvider,
  useDeleteProvider,
  useDisconnectSubscription,
  type ProviderChoice,
  type ProviderChoiceMethodsItem as Method,
} from "@/lib/api/generated";

const icons: Record<string, { src: string }> = {
  openai,
  gemini,
  xai,
  deepseek,
  groq,
  mistral,
  openrouter,
  fireworks,
  together,
  ollama,
  vllm,
  lmstudio,
};
function Icon({ id }: { id: string }) {
  return (
    <span className="provider-icon">
      {Object.hasOwn(icons, id) ? (
        <img width="29" height="29" alt="" src={icons[id].src} />
      ) : (
        <Server />
      )}
    </span>
  );
}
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
          {[false, true].map((local) => {
            const choices = data.provider_catalog.filter(
              (p) => !!p.local === local,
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
                    <button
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
                      <Icon id={item.id} />
                      <span className="provider-label">
                        {item.name}
                        <small>
                          {item.methods.map((m) => labels[m]).join(" or ")}
                        </small>
                      </span>
                      <ArrowRight />
                    </button>
                  ))}
                </div>
              </div>
            );
          })}
        </section>
      ) : (
        <section className="panel connect-panel">
          {!editing && (
            <button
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
            </button>
          )}
          <h2 ref={heading} tabIndex={-1}>
            <Icon id={provider.id} />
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
                  <button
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
                  </button>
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
                    location.assign("/providers/provider-" + name);
                  },
                  editing ? "Connection updated." : "Provider connected.",
                );
              }}
            >
              <label>
                Connection name
                <input
                  required
                  name="name"
                  defaultValue={editing ?? suggestion}
                  readOnly={!!editing}
                  maxLength={48}
                  pattern="[a-zA-Z0-9_\-]+"
                />
              </label>
              <label className="wide">
                API base URL
                <input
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
                  or /chat/completions. Private hosts must be approved by the
                  operator. {method === "api_key" && "API keys require HTTPS."}
                </small>
              </label>
              {method === "api_key" && (
                <label>
                  API key
                  <input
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
                </label>
              )}
              {changed && current?.has_key && (
                <small className="wide">
                  Enter a new key for this URL. The saved key stays bound to the
                  previous URL until you save.
                </small>
              )}
              <details className="wide">
                <summary>Advanced settings</summary>
                <label>
                  Concurrent requests
                  <input
                    type="number"
                    name="limit"
                    min={1}
                    max={256}
                    required
                    defaultValue={current?.concurrency ?? 8}
                  />
                </label>
              </details>
              <div className="actions wide">
                <button type="submit" className="primary" disabled={busy}>
                  {editing ? "Save changes" : "Connect " + provider.name}
                </button>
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
  const entries = Object.entries(data.providers);
  const remove = useDeleteProvider({ request: options });
  const disconnect = useDisconnectSubscription({ request: options });
  const rename = useRenameConnection({ request: options });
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
      history.replaceState(null, "", "/providers");
    }
  }, [view]);
  const connections = [
    ...data.subscriptions.map((name) => ({
      name,
      id: "openai",
      brand: "OpenAI",
      auth: "OAuth · ChatGPT",
      kind: "oauth" as const,
    })),
    ...entries.map(([name, p]) => ({
      name,
      id: p.provider_id,
      brand: p.provider_name,
      auth: p.oauth ? "OAuth" : p.has_key ? "API key" : "No key",
      kind: p.oauth
        ? ("oauth" as const)
        : p.has_key
          ? ("api_key" as const)
          : ("keyless" as const),
    })),
    ...data.managed_accounts.map((name) => ({
      name,
      id: "openai",
      brand: "OpenAI",
      auth: "Operator managed",
      kind: "managed" as const,
    })),
  ];

  type Connection = (typeof connections)[number];
  const subscription = (c: Connection) =>
    c.kind === "oauth" && c.id === "openai";
  const source = (c: Connection) =>
    subscription(c) || c.kind === "managed" ? "codex" : "provider";
  const href = (c: Connection) => "/providers/" + source(c) + "-" + c.name;
  function actions(c: Connection, compact = false) {
    if (c.kind === "managed")
      return <Edit href={href(c)} name={c.name} compact={compact} />;
    return (
      <div className="actions">
        <Edit href={href(c)} name={c.name} compact={compact} />
        <Confirm
          label="Delete"
          title={"Delete " + c.name + "?"}
          compact={compact}
          busy={busy}
          action={() =>
            void run(async () => {
              await (subscription(c) ? disconnect : remove).mutateAsync({
                name: c.name,
              });
              if (!compact) location.replace("/providers");
            }, "Connection removed.")
          }
        >
          {subscription(c)
            ? "This removes the saved ChatGPT login and stops active requests."
            : "This removes the connection, its stored credentials and its model rules."}{" "}
          Applications using this connection will lose access.
        </Confirm>
      </div>
    );
  }
  if (view === "add") return <Connect ctx={ctx} />;
  if (view === "list")
    return (
      <>
        {failed && <p role="alert">{failed}</p>}
        <Table
          rows={connections}
          label="providers"
          add="Add provider"
          href="/providers"
          empty="Add a provider to connect your first account."
          columns={[
            {
              label: "Connection",
              value: (c) => c.name,
              render: (c) => (
                <a className="identity" href={href(c)}>
                  <Icon id={c.id} />
                  {c.name}
                </a>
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
  const c = connections.find((c) => href(c) === "/providers/" + recordId());
  if (!c) return <Missing href="/providers" />;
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
      <Panel title={c.name}>
        <div className="record-head">
          <span className="identity">
            <Icon id={c.id} />
            {c.brand}
          </span>
          {actions(c)}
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
                <a key="group" href={"/pools/" + group}>
                  {group}
                </a>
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
          ]}
        />
        <Features ctx={ctx} name={route} />
        <a href={"/models?provider=" + route}>View models</a>
      </Panel>
    );
  }
  if (c.kind === "managed") return <Features ctx={ctx} name={c.name} edit />;
  return (
    <>
      <Features ctx={ctx} name={c.name} edit />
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
          <label>
            Name
            <input
              required
              name="name"
              disabled={locked || busy}
              defaultValue={c.name}
              pattern="[a-zA-Z0-9_\-]+"
              maxLength={48}
            />
          </label>
          <div className="actions">
            <a href={href(c)} className="button">
              Cancel
            </a>
            <button className="primary" disabled={locked || busy}>
              Rename
            </button>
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
    add: "Add provider",
    edit: "Edit connection",
    detail: "Connection details",
  };
  const descriptions = {
    list: "Manage the accounts available to your applications.",
    add: "Choose a provider and connect an account.",
    detail: "Review authentication and routing for this connection.",
    edit: "Rename the connection or update its authentication settings.",
  };
  return (
    <Workspace
      title="Providers"
      page={pages[view]}
      description={descriptions[view]}
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
