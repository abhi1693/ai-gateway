"use client";
import { Summary as CostSummary } from "./costs/shared";
import { visit, replacePage } from "@/lib/navigation";
import { requestLink } from "./monitoring/links";
import { Badge, Button, Link, Input, Select, Label } from "@/ui/atoms";

import { tokenState } from "./token-state";
import { useEffect, useState } from "react";
import { CopyField } from "@/ui/molecules/fields";
import { KeyRound, Pause, Play, RefreshCw } from "lucide-react";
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
  const published = Object.keys(data.aliases).filter(
    (name) =>
      data.aliases[name].published !== false &&
      data.aliases[name].enabled !== false,
  );
  const [aliases, setAliases] = useState<string[] | null>(
    policy?.aliases ?? null,
  );
  const [models, setModels] = useState<string[] | null>(policy?.models ?? null);
  const [query, setQuery] = useState("");
  const choosing = models !== null;
  const modelsQuery = useListModels(undefined, {
    query: { enabled: choosing },
  });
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
              aliases,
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
        <Label>
          Token name
          <Input
            name="name"
            autoFocus
            required
            maxLength={100}
            pattern=".*\S.*"
            defaultValue={token?.name}
            placeholder="e.g. Research service"
          />
        </Label>
        <Label>
          Expires at (local time)
          <Input
            type="datetime-local"
            name="expires"
            min={localDate(Date.now() / 1000 + 60)}
            defaultValue={localDate(policy?.expires)}
          />
          <small>Leave blank for no expiration.</small>
        </Label>
        {Object.keys(data.projects).length > 0 && (
          <Label className="wide">
            Project
            <Select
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
            </Select>
          </Label>
        )}
        {data.native_projects.includes(project) && (
          <small className="wide">
            This project allows native Codex access only when the token has no
            alias, provider account, model, rate or usage restrictions.
          </small>
        )}
        <fieldset className="wide">
          <legend>Alias access</legend>
          <Label className="check">
            <Input
              type="checkbox"
              checked={aliases !== null}
              onChange={(e) => setAliases(e.target.checked ? [] : null)}
            />
            Limit this token to selected aliases
          </Label>
          {aliases && (
            <div className="token-grid">
              {[...new Set([...published, ...aliases])].sort().map((name) => (
                <Label key={name} className="check">
                  <Input
                    type="checkbox"
                    checked={aliases.includes(name)}
                    onChange={() => setAliases(toggle(aliases, name))}
                  />
                  {name}
                  {!published.includes(name) && " · Unavailable"}
                </Label>
              ))}
            </div>
          )}
          <small>
            {aliases === null ? (
              "Provider accounts and aliases are available within the grants below."
            ) : published.length ? (
              "Choose at least one alias. Direct calls are blocked. Include its answer, decision and evaluation models in the grants below."
            ) : (
              <>
                No aliases available.{" "}
                <Link href="/aliases/add">Add an alias</Link>
              </>
            )}
          </small>
        </fieldset>
        <fieldset className="wide">
          <legend>Provider accounts</legend>
          <Label className="check">
            <Input
              type="checkbox"
              checked={connections === null}
              onChange={(e) =>
                setConnections(e.target.checked ? null : items.map((i) => i.id))
              }
            />
            Include all current and future provider accounts
          </Label>
          <div className="token-grid">
            {items.map((i) => (
              <Label key={i.id} className="check">
                <Input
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
              </Label>
            ))}
          </div>
          {!items.length ? (
            <small>
              No provider accounts available.{" "}
              <Link href="/providers/connections/add">Connect a provider</Link>
            </small>
          ) : (
            <small>
              {connections === null
                ? "New provider accounts are included automatically."
                : allowed.size
                  ? "Only checked provider accounts can be used. Select one OpenAI account to pin it."
                  : "Select at least one provider account."}
            </small>
          )}
        </fieldset>
        <fieldset className="wide">
          <legend>Models</legend>
          <Label className="check">
            <Input
              type="checkbox"
              checked={!choosing}
              onChange={(e) => setModels(e.target.checked ? null : [])}
            />
            Allow all enabled models
          </Label>
          {models && (
            <>
              <Input
                aria-label="Filter models"
                type="search"
                placeholder="Find a model"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              {!catalog && !failed && <small>Loading models…</small>}
              {(failed || sources.some((s) => s.error)) && (
                <Button
                  type="button"
                  onClick={() => void modelsQuery.refetch()}
                >
                  Retry unavailable catalogs
                </Button>
              )}
              <div className="token-grid">
                {ids.map((id) => (
                  <Label className="check" key={id}>
                    <Input
                      type="checkbox"
                      checked={models.includes(id)}
                      onChange={() => setModels(toggle(models, id))}
                    />
                    {id}
                    {!available.has(id) &&
                      catalog &&
                      " (currently unavailable)"}
                  </Label>
                ))}
              </div>
              <small>
                {models.length} selected · A model ID applies across the
                selected provider accounts.
              </small>
            </>
          )}
        </fieldset>
        <fieldset className="wide">
          <legend>Usage limits</legend>
          <div className="token-limits">
            <Label>
              Inference requests per minute
              <Input
                name="rpm"
                type="number"
                min={1}
                max={10000}
                placeholder="Project default"
                defaultValue={policy?.rpm ?? ""}
              />
            </Label>
            <Label>
              Token budget
              <Input
                name="budget"
                type="number"
                min={1}
                max={1e12}
                placeholder="Unlimited"
                defaultValue={policy?.budget ?? ""}
              />
            </Label>
            <Label>
              Reset
              <Select name="period" defaultValue={policy?.period ?? "month"}>
                <option value="day">Daily (UTC)</option>
                <option value="month">Monthly (UTC)</option>
              </Select>
            </Label>
          </div>
          <small>
            Budgets count reported input and output tokens. One request runs at
            a time. The last response can exceed the budget. Missing usage
            blocks further requests for that period.
          </small>
        </fieldset>
        <div className="actions wide">
          <Button type="button" disabled={busy} onClick={() => close()}>
            Cancel
          </Button>
          <Button
            variant="primary"
            disabled={
              busy ||
              aliases?.length === 0 ||
              connections?.length === 0 ||
              models?.length === 0
            }
          >
            {token ? "Save changes" : "Create token"}
          </Button>
        </div>
      </form>
    </Panel>
  );
}

function Secret({ value, done }: { value: string; done: () => void }) {
  return (
    <Panel title="Save your token">
      <p>
        This secret is shown once. Store it in your application’s secret
        manager.
      </p>
      <CopyField label="API token" value={value} autoFocus>
        <Button variant="primary" onClick={done}>
          Done
        </Button>
      </CopyField>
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
  const state = (t: TokenInfo) => tokenState(t, now);
  const href = (t: TokenInfo) => "/tokens/" + t.id;
  const badge = (t: TokenInfo) => (
    <Badge muted={state(t) !== "Active"}>{state(t)}</Badge>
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
            <Button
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
            </Button>
            <Confirm
              busy={busy}
              label="Rotate"
              title={"Rotate " + t.name + "?"}
              icon={<RefreshCw />}
              action={() =>
                run(async () => {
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
            run(async () => {
              await revoke.mutateAsync({ identifier });
              if (!compact) replacePage("/tokens");
            }, "Token revoked.")
          }
        >
          Applications using this token will permanently lose access. Pending
          jobs will be cancelled. Saved results stay in Jobs until they expire
          or you erase them.
        </Confirm>
      </div>
    );
  }
  if (secret)
    return (
      <Secret
        value={secret.token}
        done={() => replacePage("/tokens/" + secret.id)}
      />
    );
  if (view === "list")
    return (
      <Table
        label="tokens"
        add="Add token"
        href="/tokens"
        rows={data.tokens}
        empty="Create a token for your first application."
        columns={[
          {
            label: "Token",
            value: (t) => t.name,
            render: (t) => (
              <Link className="identity" href={href(t)}>
                <KeyRound />
                {t.name}
              </Link>
            ),
          },
          { label: "Status", value: state, render: badge },
          { label: "Provider accounts", value: scope },
          {
            label: "Last request",
            value: (t) => t.last_used ?? 0,
            render: (t) => (t.last_used ? format(t.last_used) : "Never"),
          },
          {
            label: "Actions",
            rowAction: true,
            render: (t) => actions(t, true),
          },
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
          else visit(t ? href(t) : "/tokens");
        }}
      />
    );
  if (!t) return <Missing href="/tokens" />;
  const p = t.policy;
  return (
    <Panel title={t.name}>
      <CostSummary filters={{ token: t.id, group: "model" }} showTop />
      <Link href={requestLink({ token_id: t.id })}>View requests</Link>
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
          [
            "Alias access",
            p.aliases
              ? p.aliases.join(", ") || "No aliases"
              : "Direct models and aliases",
          ],
          ["Provider accounts", scope(t)],
          ["Models", p.models?.join(", ") ?? "All enabled"],
          ["Created", format(t.created)],
          ["Expiration", p.expires ? format(p.expires) : "No expiration"],
          ["Last request", t.last_used ? format(t.last_used) : "Never"],
          ["Inference requests", t.requests.toLocaleString()],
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
    list: undefined,
    add: "Choose a scope and limits for this application.",
    detail: "Review access, usage and expiration.",
    edit: "Change the permissions and limits for this application.",
  };
  return (
    <Workspace
      title="API tokens"
      pollWorkspace={view === "list" || view === "detail"}
      page={pages[view]}
      description={descriptions[view]}
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
