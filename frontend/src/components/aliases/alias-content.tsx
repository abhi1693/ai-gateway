"use client";

import { Summary as CostSummary } from "@/components/costs/summary";
import { replacePage } from "@/lib/navigation";
import type { ReactNode } from "react";
import { AliasSections } from "./alias-sections";
import { imageSummary } from "@/components/image-features";
import { OpenPlayground } from "@/components/playground/open-playground";
import { Badge, Link } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import {
  useDeleteAlias,
  type Alias,
  type AliasStrategy,
} from "@/lib/api/generated";
import { Confirm } from "@/ui/organisms/confirm";
import { Edit } from "@/components/resources/edit";
import { DetailList } from "@/ui/templates/detail";
import { Missing } from "@/components/resources/missing";
import { Table } from "@/ui/organisms/table";
import { recordId, type View } from "@/components/resources/records";
import type { Context } from "@/components/workspace/context";
import { aliasStatus, targetLabel } from "./graph";
import { AliasLinks } from "./alias-links";
import { TargetList } from "./target-list";
import { strategyDescription, strategies } from "./strategies";
import {
  limits,
  limitKeys,
  href,
  failoverMode,
  automaticFailover,
} from "./policy";
import { AliasEditor } from "./alias-editor";

export function AliasContent({
  ctx,
  view,
}: Readonly<{ ctx: Context; view: View }>) {
  const { data, options, run, busy } = ctx;
  const del = useDeleteAlias({ request: options });
  const aliases = data.aliases ?? {};
  const name = recordId();
  const row = Object.hasOwn(aliases, name) ? aliases[name] : undefined;
  function actions(id: string, compact = false) {
    return (
      <div className="actions">
        {!compact && aliasStatus(aliases[id]) === "Published" && (
          <OpenPlayground target={id} />
        )}
        <Edit href={href(id)} name={id} compact={compact} />
        <Confirm
          compact={compact}
          label="Delete"
          title={"Delete alias " + id + "?"}
          busy={busy}
          action={() =>
            run(async () => {
              await del.mutateAsync({
                name: id,
                params: { revision: data.revision },
              });
              if (!compact) replacePage("/aliases");
            }, "Alias deleted.")
          }
        >
          Clients using {id} will stop working. Provider accounts remain
          available.
        </Confirm>
      </div>
    );
  }
  if (view === "list")
    return (
      <Table
        label="aliases"
        rows={Object.entries(aliases)}
        add="Add alias"
        href="/aliases"
        empty="No aliases yet. Give a model or a group of targets a single name."
        columns={[
          {
            label: "Alias",
            value: ([id]) => id,
            render: ([id, r]) => (
              <>
                <Link href={href(id)}>{id}</Link>
                {r.description && <small>{r.description}</small>}
              </>
            ),
          },
          {
            label: "Strategy",
            value: ([, r]) => strategies[r.strategy ?? "direct"],
          },
          {
            label: "Targets",
            value: ([, r]) => r.targets.map(targetLabel).join(", "),
            render: ([, r]) => (
              <>
                {r.targets
                  .slice(0, 2)
                  .map(targetLabel)
                  .join(r.strategy === "failover" ? " → " : ", ")}
                {r.targets.length > 2 ? " +" + (r.targets.length - 2) : ""}
              </>
            ),
          },
          {
            label: "Access",
            value: ([, r]) => aliasStatus(r),
            render: ([, r]) => (
              <Badge muted={aliasStatus(r) !== "Published"}>
                {aliasStatus(r)}
              </Badge>
            ),
          },
          {
            label: "Actions",
            rowAction: true,
            render: ([id]) => actions(id, true),
          },
        ]}
      />
    );
  if (view !== "add" && !row) return <Missing href="/aliases" />;
  if (view !== "detail" || !row)
    return <AliasEditor ctx={ctx} name={name} current={row} />;
  const status = aliasStatus(row);
  const strategy = row.strategy ?? "direct";
  const parents = Object.keys(aliases).filter((n) =>
    aliases[n].targets.some((t) => t.alias === name),
  );
  const fallbackDescription = () => {
    if (row.require_primary)
      return "The primary is required. Only a failed validation can trigger a fallback.";
    return row.weighted_fallbacks
      ? "Start with the primary. Distribute fallback requests by weight."
      : strategyDescription(strategy);
  };
  return (
    <>
      <div className="record-head alias-header">
        <div className="alias-position">
          <Badge muted={status !== "Published"}>{status}</Badge>
          {status === "Published" ? (
            <>
              Model ID <CopyField inline label="model ID" value={name} />
            </>
          ) : (
            <span>
              {status === "Internal"
                ? "Only other aliases can call this alias."
                : "This alias is unavailable for requests."}
            </span>
          )}
        </div>
        {actions(name)}
      </div>
      {row.description && (
        <p className="alias-description">{row.description}</p>
      )}
      <AliasSections name={name} ctx={ctx}>
        <div className="alias-overview">
          <section className="alias-options">
            <h2>{strategies[strategy]}</h2>
            <p>{fallbackDescription()}</p>
            <TargetList alias={row} graph={aliases} />
            {parents.length > 0 && (
              <div className="alias-position">
                Used by <AliasLinks names={parents} />
              </div>
            )}
          </section>
          <section className="alias-options">
            <h2>Request policy</h2>
            <DetailList
              className="facts"
              items={policyFacts(row, strategy, !!data.searxng_configured)}
            />
          </section>
        </div>
      </AliasSections>
      <CostSummary filters={{ alias: name, group: "role" }} showTop />
    </>
  );
}

function policyFacts(row: Alias, strategy: AliasStrategy, searxng: boolean) {
  const facts: [string, ReactNode][] = [];
  if (strategy === "canary")
    facts.push(["Candidate traffic", (row.trial_percent ?? 0) + "%"]);
  if (
    row.targets.length > 1 ||
    row.targets[0]?.alias ||
    row.targets[0]?.catalog
  ) {
    const enabled = row.failover_enabled !== false && !row.require_primary;
    const policy = failoverMode(row) === "custom" ? "Custom" : "Automatic";
    const attempts =
      row.failover_attempts ?? automaticFailover.failover_attempts;
    const attemptUnit = attempts === 1 ? " attempt" : " attempts";
    facts.push([
      "Failover",
      enabled ? policy + " · " + attempts + attemptUnit : "Off",
    ]);
    if (enabled)
      facts.push([
        "Session affinity",
        row.session_affinity === false ? "Off" : "On",
      ]);
  }
  if (row.decision) {
    facts.push([
      "Decision model",
      row.decision.connection + "/" + row.decision.model,
    ]);
    facts.push([
      "Decision cache",
      row.decision_cache_seconds
        ? row.decision_cache_seconds + " seconds"
        : "Off",
    ]);
    if (row.routine_tiebreak)
      facts.push(["Routine tie preference", row.routine_tiebreak]);
  }
  if (row.fallback_model) facts.push(["Fallback model", row.fallback_model]);
  if (row.weights)
    facts.push([
      "Weights",
      Object.entries(row.weights)
        .map(([k, v]) => k + " " + v + "%")
        .join(" · "),
    ]);
  if (row.prefer_subscriptions) facts.push(["Subscriptions", "Preferred"]);
  if (row.reasoning_effort || row.allow_reasoning === false)
    facts.push([
      "Reasoning effort",
      row.allow_reasoning === false ? "Blocked" : row.reasoning_effort,
    ]);
  const validation = [
    row.validate_output && "Check output",
    row.require_search && "Require search",
    row.output_schema &&
      (row.send_schema ? "Generate with saved schema" : "Saved schema"),
    row.checks?.length && row.checks.length + " field checks",
    row.evaluator && "Evaluator · " + row.evaluator.model,
    (row.max_attempts ?? 1) > 1 && "Up to " + row.max_attempts + " attempts",
  ]
    .filter(Boolean)
    .join(" · ");
  facts.push(["Validation", validation || "Off"]);
  facts.push(["Streaming", row.streaming === false ? "Blocked" : "Allowed"]);
  function searchMode() {
    if (row.web_search === "enable") return "Always on";
    return row.web_search === "deny" ? "Blocked" : "On request";
  }
  facts.push(["Web search", searchMode()]);
  if (searxng && row.web_search !== "deny") {
    function searchProvider() {
      if (row.search_provider === "searxng") return "SearXNG";
      return row.search_provider === "provider"
        ? "Provider only"
        : "Gateway default";
    }
    facts.push(["Search provider", searchProvider()]);
    if (row.search_provider === "searxng")
      facts.push([
        "Search query",
        row.require_search_query
          ? "Separate query required"
          : "Latest message by default",
      ]);
  }
  function outputPolicy() {
    if (row.structured_output === "require") return "Required";
    return row.structured_output === "deny" ? "Blocked" : "On request";
  }
  facts.push(["Structured output", outputPolicy()]);
  facts.push(["Image permissions", imageSummary(row)]);
  const budgets = [
    row.deadline_ms && row.deadline_ms + " ms",
    row.max_calls && row.max_calls + " calls",
    row.max_tokens_per_call && row.max_tokens_per_call + " tokens per call",
    row.max_searches != null && row.max_searches + " searches",
    row.max_total_tokens && row.max_total_tokens + " reported tokens",
    row.max_output_tokens && row.max_output_tokens + " output tokens",
    row.max_web_operations != null &&
      row.max_web_operations + " web operations",
    row.quota_reserve_pct && row.quota_reserve_pct + "% reserve",
    row.concurrency && row.concurrency + " in flight",
    row.strict_limits && "Strict limits",
  ]
    .filter(Boolean)
    .join(" · ");
  if (budgets) facts.push(["Request limits", budgets]);
  for (const k of limitKeys)
    if (row[k] != null) facts.push([limits[k], row[k]]);
  for (const [task, models] of Object.entries(row.task_rules ?? {}))
    facts.push(["Task · " + task, models.join(" → ")]);
  return facts;
}
