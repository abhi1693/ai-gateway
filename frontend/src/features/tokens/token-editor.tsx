"use client";

import { fieldText } from "@/lib/field-value";
import { compareIdentifiers } from "@/lib/compare";
import { Checkbox } from "@/ui/molecules/fields";
import { Form, Fieldset, Button, Link, Input, Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { useState } from "react";
import { Panel } from "@/features/workspace/panel";
import type { Context } from "@/features/workspace/context";
import {
  useCreateToken,
  useUpdateToken,
  useListModels,
  type TokenInfo,
  type TokenSecret,
} from "@/lib/api/generated";
import { personal } from "./token-fields";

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

export function TokenEditor({
  ctx,
  token,
  close,
}: Readonly<{
  ctx: Context;
  token?: TokenInfo;
  close: (secret?: TokenSecret) => void;
}>) {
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
  const codexAccounts = [...data.subscriptions, ...data.managed_accounts]
    .filter(
      (n) =>
        permitted("codex") && (!data.pins[project] || data.pins[project] === n),
    )
    .map((name) => ({ id: "codex/" + name, name, brand: "OpenAI · Codex" }));
  const items = [
    ...codexAccounts,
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
  const unavailable = [...new Set(connections)].filter(
    (id) => !allowed.has(id),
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
    ...new Set([...(models ?? []), ...[...available].sort(compareIdentifiers)]),
  ].filter((id) => id.toLowerCase().includes(query.toLowerCase()));
  const renderAccounts = () => {
    if (!items.length)
      return (
        <small>
          No provider accounts available.{" "}
          <Link href="/providers/connections/add">Connect a provider</Link>
        </small>
      );
    if (unavailable.length)
      return <small>Remove unavailable provider accounts before saving.</small>;
    if (connections && !allowed.size)
      return <small>Select at least one provider account.</small>;
    return connections && codexAccounts.length > 1 ? (
      <small>
        Select a single ChatGPT account to pin Codex requests to it.
      </small>
    ) : null;
  };
  const renderAccess = () => {
    if (aliases === null)
      return "Provider accounts and aliases are available within the grants below.";
    return published.length ? (
      "Choose at least one alias. Direct calls are blocked. Include its answer, decision and evaluation models in the grants below."
    ) : (
      <>
        No aliases available. <Link href="/aliases/add">Add an alias</Link>
      </>
    );
  };
  return (
    <Panel title={token ? "Edit token" : "Create token"}>
      <Form
        className="token-editor"
        onSubmit={(fields) => {
          const expiry = fieldText(fields.get("expires"));
          const body = {
            name: fieldText(fields.get("name")).trim(),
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
        <Fieldset className="wide" legend="Alias access">
          <Checkbox
            checked={aliases !== null}
            onChange={(e) => setAliases(e.target.checked ? [] : null)}
          >
            Limit this token to selected aliases
          </Checkbox>
          {aliases && (
            <div className="token-grid">
              {[...new Set([...published, ...aliases])]
                .sort(compareIdentifiers)
                .map((name) => (
                  <Checkbox
                    key={name}
                    checked={aliases.includes(name)}
                    onChange={() => setAliases(toggle(aliases, name))}
                  >
                    {name}
                    {!published.includes(name) && " · Unavailable"}
                  </Checkbox>
                ))}
            </div>
          )}
          <small>{renderAccess()}</small>
        </Fieldset>
        <Fieldset className="wide" legend="Provider accounts">
          <Checkbox
            checked={connections === null}
            onChange={(e) =>
              setConnections(e.target.checked ? null : items.map((i) => i.id))
            }
          >
            Include all current and future provider accounts
          </Checkbox>
          <div className="token-grid">
            {items.map((i) => (
              <Checkbox
                key={i.id}
                checked={allowed.has(i.id)}
                onChange={() =>
                  setConnections(
                    toggle(connections ?? items.map((x) => x.id), i.id),
                  )
                }
              >
                <span>
                  {i.name}
                  <small>{i.brand}</small>
                </span>
              </Checkbox>
            ))}
            {unavailable.map((id) => (
              <Checkbox
                key={id}
                checked
                onChange={() =>
                  setConnections(
                    (current) =>
                      current && current.filter((value) => value !== id),
                  )
                }
              >
                {id} · Unavailable
              </Checkbox>
            ))}
          </div>
          {renderAccounts()}
        </Fieldset>
        <Fieldset className="wide" legend="Models">
          <Checkbox
            checked={!choosing}
            onChange={(e) => setModels(e.target.checked ? null : [])}
          >
            Allow all enabled models
          </Checkbox>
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
                  <Checkbox
                    key={id}
                    checked={models.includes(id)}
                    onChange={() => setModels(toggle(models, id))}
                  >
                    {id}
                    {!available.has(id) &&
                      catalog &&
                      " (currently unavailable)"}
                  </Checkbox>
                ))}
              </div>
              <small>
                {models.length} selected · A model ID applies across the
                selected provider accounts.
              </small>
            </>
          )}
        </Fieldset>
        <Fieldset className="wide" legend="Usage limits">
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
        </Fieldset>
        <div className="actions wide">
          <Button type="button" disabled={busy} onClick={() => close()}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={
              busy ||
              aliases?.length === 0 ||
              connections?.length === 0 ||
              unavailable.length > 0 ||
              models?.length === 0
            }
          >
            {token ? "Save changes" : "Create token"}
          </Button>
        </div>
      </Form>
    </Panel>
  );
}
