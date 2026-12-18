"use client";
import { useEffect, useRef, useState } from "react";
import { Copy, KeyRound, Pause, Play, RefreshCw } from "lucide-react";
import {
  Table,
  Confirm,
  Edit,
  Facts,
  Missing,
  recordId,
  type View,
} from "./resources";
import { Panel, Workspace, type Context } from "@/components/workspace";
import {
  useCreateToken,
  useSetTokenStatus,
  useUpdateToken,
  useRotateToken,
  useRevokeToken,
  useListModels,
  type TokenInfo,
  type TokenSecret,
} from "@/lib/api/generated";

const personal = "_personal";
const format = (timestamp: number) =>
  new Date(timestamp * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
function localDate(timestamp?: number | null) {
  if (!timestamp) return "";
  const d = new Date(timestamp * 1000);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}
function toggle(values: string[], id: string) {
  return values.includes(id) ? values.filter((x) => x !== id) : [...values, id];
}

function Editor({
  ctx,
  token,
  close,
}: {
  ctx: Context;
  token?: TokenInfo;
  close: (secret?: TokenSecret) => void;
}) {
  const { data, busy, run, options } = ctx;
  const policy = token?.policy;
  const [project, setProject] = useState(token?.project ?? personal);
  const [connections, setConnections] = useState<string[] | null>(
    policy?.connections ?? null,
  );
  const [models, setModels] = useState<string[] | null>(policy?.models ?? null);
  const [query, setQuery] = useState("");
  const choosing = models !== null;
  const modelsQuery = useListModels({ query: { enabled: choosing } });
  const { data: catalog, isError: failed } = modelsQuery;
  const create = useCreateToken({ request: options });
  const update = useUpdateToken({ request: options });
  const permitted = (name: string) =>
    project === personal || data.projects[project]?.includes(name);
  const items = [
    ...[...data.subscriptions, ...data.managed_accounts]
      .filter(
        (n) =>
          permitted("codex") &&
          (!data.pins[project] || data.pins[project] === n),
      )
      .map((name) => ({ id: "codex/" + name, name, brand: "OpenAI · Codex" })),
    ...Object.entries(data.providers)
      .filter(([name]) => permitted(name))
      .map(([name, p]) => ({
        id: "provider/" + name,
        name,
        brand: p.provider_name,
      })),
  ];
  const allowed = new Set(
    items
      .filter((i) => !connections || connections.includes(i.id))
      .map((i) => i.id),
  );
  const sources = catalog?.filter((s) => allowed.has(s.source)) ?? [];
  const available = new Set(
    sources.flatMap((s) =>
      Object.entries(s.models ?? {})
        .filter(([, status]) => status !== "hidden" && status !== "disabled")
        .map(([id]) => id),
    ),
  );
  const ids = [
    ...new Set([...(models ?? []), ...[...available].sort()]),
  ].filter((id) => id.toLowerCase().includes(query.toLowerCase()));
  return (
    <Panel title={token ? "Edit token" : "Create token"}>
      <form
        className="token-editor"
        onSubmit={(e) => {
          e.preventDefault();
          const fields = new FormData(e.currentTarget);
          const expiry = String(fields.get("expires"));
          const body = {
            name: String(fields.get("name")).trim(),
            project,
            policy: {
              connections,
              models,
              expires: expiry
                ? Math.floor(new Date(expiry).getTime() / 1000)
                : null,
              rpm: Number(fields.get("rpm")) || null,
              budget: Number(fields.get("budget")) || null,
              period:
                fields.get("period") === "day"
                  ? ("day" as const)
                  : ("month" as const),
              paused: policy?.paused ?? false,
            },
          };
          void run(
            async () => {
              if (token) {
                await update.mutateAsync({ identifier: token.id, data: body });
                close();
              } else {
                try {
                  close(await create.mutateAsync({ data: body }));
                } finally {
                  create.reset();
                }
              }
            },
            token ? "Token updated." : "Token created.",
          );
        }}
      >
        <label>
          Token name
          <input
            name="name"
            autoFocus
            required
            maxLength={100}
            pattern=".*\S.*"
            defaultValue={token?.name}
            placeholder="e.g. Research service"
          />
        </label>
        <label>
          Expires at (local time)
          <input
            type="datetime-local"
            name="expires"
            min={localDate(Date.now() / 1000 + 60)}
            defaultValue={localDate(policy?.expires)}
          />
          <small>Leave blank for no expiration.</small>
        </label>
        {Object.keys(data.projects).length > 0 && (
          <label className="wide">
            Project
            <select
              value={project}
              onChange={(e) => {
                setProject(e.target.value);
                setConnections([]);
                setModels(null);
              }}
            >
              <option value={personal}>Personal workspace</option>
              {Object.keys(data.projects).map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </label>
        )}
        {data.native_projects.includes(project) && (
          <small className="wide">
            This project allows native Codex access only when the token has no
            connection, model, rate or usage restrictions.
          </small>
        )}
        <fieldset className="wide">
          <legend>Connections</legend>
          <label className="check">
            <input
              type="checkbox"
              checked={connections === null}
              onChange={(e) =>
                setConnections(e.target.checked ? null : items.map((i) => i.id))
              }
            />
            Include all current and future connections
          </label>
          <div className="token-grid">
            {items.map((i) => (
              <label key={i.id} className="check">
                <input
                  type="checkbox"
                  checked={allowed.has(i.id)}
                  onChange={() =>
                    setConnections(
                      toggle(connections ?? items.map((x) => x.id), i.id),
                    )
                  }
                />
                <span>
                  {i.name}
                  <small>{i.brand}</small>
                </span>
              </label>
            ))}
          </div>
          {!items.length ? (
            <small>
              No connections available.{" "}
              <a href="/providers">Connect a provider</a>
            </small>
          ) : (
            <small>
              {connections === null
                ? "New connections are included automatically."
                : allowed.size
                  ? "Only checked connections can be used. Select one OpenAI account to pin it."
                  : "Select at least one connection."}
            </small>
          )}
        </fieldset>
        <fieldset className="wide">
          <legend>Models</legend>
          <label className="check">
            <input
              type="checkbox"
              checked={!choosing}
              onChange={(e) => setModels(e.target.checked ? null : [])}
            />
            Allow all enabled models
          </label>
          {models && (
            <>
              <input
                aria-label="Filter models"
                type="search"
                placeholder="Find a model"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              {!catalog && !failed && <small>Loading models…</small>}
              {(failed || sources.some((s) => s.error)) && (
                <button
                  type="button"
                  onClick={() => void modelsQuery.refetch()}
                >
                  Retry unavailable catalogs
                </button>
              )}
              <div className="token-grid">
                {ids.map((id) => (
                  <label className="check" key={id}>
                    <input
                      type="checkbox"
                      checked={models.includes(id)}
                      onChange={() => setModels(toggle(models, id))}
                    />
                    {id}
                    {!available.has(id) &&
                      catalog &&
                      " (currently unavailable)"}
                  </label>
                ))}
              </div>
              <small>
                {models.length} selected · A model ID applies across the
                selected connections.
              </small>
            </>
          )}
        </fieldset>
        <fieldset className="wide">
          <legend>Usage limits</legend>
          <div className="token-limits">
            <label>
              Chat requests per minute
              <input
                name="rpm"
                type="number"
                min={1}
                max={10000}
                placeholder="Project default"
                defaultValue={policy?.rpm ?? ""}
              />
            </label>
            <label>
              Token budget
              <input
                name="budget"
                type="number"
                min={1}
                max={1e12}
                placeholder="Unlimited"
                defaultValue={policy?.budget ?? ""}
              />
            </label>
            <label>
              Reset
              <select name="period" defaultValue={policy?.period ?? "month"}>
                <option value="day">Daily (UTC)</option>
                <option value="month">Monthly (UTC)</option>
              </select>
            </label>
          </div>
          <small>
            Budgets count reported input and output tokens. One chat runs at a
            time. The last response can exceed the budget. Missing usage blocks
            further chats for that period.
          </small>
        </fieldset>
        <div className="actions wide">
          <button type="button" disabled={busy} onClick={() => close()}>
            Cancel
          </button>
          <button
            className="primary"
            disabled={busy || connections?.length === 0 || models?.length === 0}
          >
            {token ? "Save changes" : "Create token"}
          </button>
        </div>
      </form>
    </Panel>
  );
}

function Secret({ value, done }: { value: string; done: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [feedback, setFeedback] = useState("");

  async function copyToken() {
    setFeedback("");
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(value);
        setFeedback("Token copied.");
        return;
      }
    } catch {
      // Clipboard permissions can be denied even on a secure origin.
    }

    // LAN HTTP can lack the Clipboard API. Copy only the visible token field.
    const field = input.current;
    if (!field) return;
    field.focus();
    field.select();
    field.setSelectionRange(0, field.value.length);
    try {
      if (document.activeElement === field && document.execCommand("copy")) {
        setFeedback("Token copied.");
        return;
      }
    } catch {
      // Keep the token selected for the browser's manual Copy action.
    }
    setFeedback(
      "Automatic copy was blocked. Use Ctrl+C, ⌘C, or your device’s Copy action on the selected token.",
    );
  }

  return (
    <Panel title="Save your token">
      <p>
        This secret is shown once. Store it in your application’s secret
        manager.
      </p>
      <div className="secret">
        <label>
          API token
          <input
            ref={input}
            autoFocus
            readOnly
            value={value}
            onFocus={(e) => e.target.select()}
          />
        </label>
        <button type="button" onClick={copyToken}>
          <Copy />
          Copy
        </button>
        <button className="primary" onClick={done}>
          Done
        </button>
      </div>
      <small aria-live="polite">{feedback}</small>
    </Panel>
  );
}

function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, busy, options, run } = ctx;
  const [secret, setSecret] = useState<TokenSecret>();
  const rotate = useRotateToken({ request: options });
  const status = useSetTokenStatus({ request: options });
  const revoke = useRevokeToken({ request: options });
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 10000);
    return () => clearInterval(timer);
  }, []);
  const state = (t: TokenInfo) => {
    const p = t.policy;
    return p.expires && p.expires <= now
      ? "Expired"
      : p.paused
        ? "Paused"
        : p.connections?.length === 0
          ? "No connections"
          : p.budget && (t.used >= p.budget || t.unreported)
            ? "Budget blocked"
            : t.pending
              ? "Awaiting usage"
              : "Active";
  };
  const href = (t: TokenInfo) => "/tokens/" + t.id;
  const badge = (t: TokenInfo) => (
    <span className={state(t) === "Active" ? "pill" : "pill off"}>
      {state(t)}
    </span>
  );
  const scope = (t: TokenInfo) =>
    t.policy.connections
      ? t.policy.connections.map((x) => x.split("/")[1]).join(", ") || "None"
      : "All current and future";
  function actions(t: TokenInfo, compact = false) {
    const identifier = t.id;
    return (
      <div className="actions">
        <Edit href={href(t)} name={t.name} compact={compact} />
        {!compact && state(t) !== "Expired" && (
          <>
            <button
              disabled={busy}
              onClick={() =>
                void run(
                  () =>
                    status.mutateAsync({
                      identifier,
                      data: { paused: !t.policy.paused },
                    }),
                  t.policy.paused ? "Token resumed." : "Token paused.",
                )
              }
            >
              {t.policy.paused ? <Play /> : <Pause />}
              {t.policy.paused ? "Resume" : "Pause"}
            </button>
            <Confirm
              busy={busy}
              label="Rotate"
              title={"Rotate " + t.name + "?"}
              icon={<RefreshCw />}
              action={() =>
                void run(async () => {
                  try {
                    setSecret(await rotate.mutateAsync({ identifier }));
                  } finally {
                    rotate.reset();
                  }
                }, "Token rotated.")
              }
            >
              The current secret will stop working immediately. Update every
              application using it.
            </Confirm>
          </>
        )}
        <Confirm
          busy={busy}
          compact={compact}
          label="Revoke"
          title={"Revoke " + t.name + "?"}
          action={() =>
            void run(async () => {
              await revoke.mutateAsync({ identifier });
              if (!compact) location.replace("/tokens");
            }, "Token revoked.")
          }
        >
          Applications using this token will permanently lose access.
        </Confirm>
      </div>
    );
  }
  if (secret)
    return (
      <Secret
        value={secret.token}
        done={() => location.replace("/tokens/" + secret.id)}
      />
    );
  if (view === "list")
    return (
      <Table
        label="tokens"
        add="Add token"
        href="/tokens"
        rows={data.tokens}
        tools={
          <button
            disabled={busy}
            onClick={() => void run(async () => {}, "Usage refreshed.")}
          >
            <RefreshCw />
            Refresh
          </button>
        }
        empty="Create a token for your first application."
        columns={[
          {
            label: "Token",
            value: (t) => t.name,
            render: (t) => (
              <a className="identity" href={href(t)}>
                <KeyRound />
                {t.name}
              </a>
            ),
          },
          { label: "Status", value: state, render: badge },
          { label: "Connections", value: scope },
          {
            label: "Last chat",
            value: (t) => t.last_used ?? 0,
            render: (t) => (t.last_used ? format(t.last_used) : "Never"),
          },
          { label: "Actions", render: (t) => actions(t, true) },
        ]}
      />
    );
  const t = data.tokens.find((n) => n.id === recordId());
  if (view !== "add" && !t) return <Missing href="/tokens" />;
  if (view === "add" || view === "edit")
    return (
      <Editor
        token={t}
        ctx={ctx}
        close={(value) => {
          if (value) setSecret(value);
          else location.assign(t ? href(t) : "/tokens");
        }}
      />
    );
  if (!t) return <Missing href="/tokens" />;
  const p = t.policy;
  return (
    <Panel title={t.name}>
      <div className="record-head">
        {badge(t)}
        {actions(t)}
      </div>
      <Facts
        items={[
          [
            "Project",
            t.project === personal ? "Personal workspace" : t.project,
          ],
          ["Connections", scope(t)],
          ["Models", p.models?.join(", ") ?? "All enabled"],
          ["Created", format(t.created)],
          ["Expiration", p.expires ? format(p.expires) : "No expiration"],
          ["Last chat", t.last_used ? format(t.last_used) : "Never"],
          ["Chat requests", t.requests.toLocaleString()],
          ["Requests per minute", p.rpm ?? "Project rate"],
          [
            "Tokens this " + p.period,
            t.used.toLocaleString() +
              (p.budget ? " / " + p.budget.toLocaleString() : ""),
          ],
          ["Unreported requests", t.unreported],
        ]}
      />
    </Panel>
  );
}
export function Tokens({ view }: { view: View }) {
  const pages = {
    list: undefined,
    add: "Add token",
    edit: "Edit token",
    detail: "Token details",
  };
  const descriptions = {
    list: "Manage application access to your workspace.",
    add: "Choose a scope and limits for this application.",
    detail: "Review access, usage and expiration.",
    edit: "Change the permissions and limits for this application.",
  };
  return (
    <Workspace
      title="API tokens"
      page={pages[view]}
      description={descriptions[view]}
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
