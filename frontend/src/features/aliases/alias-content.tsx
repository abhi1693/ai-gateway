"use client";

import { Summary as CostSummary } from "@/features/costs/summary";
import { replacePage } from "@/lib/navigation";
import { AliasSections } from "./alias-sections";
import { OpenPlayground } from "@/features/playground/open-playground";
import { Badge, Link } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import { useDeleteAlias } from "@/lib/api/generated";
import { Confirm } from "@/ui/organisms/confirm";
import { Edit } from "@/features/resources/edit";
import { DetailList } from "@/ui/organisms/detail";
import { Missing } from "@/features/resources/missing";
import { Table } from "@/ui/organisms/table";
import { recordId, type View } from "@/features/resources/records";
import { canManage, type Context } from "@/features/workspace/context";
import { aliasStatus, targetLabel } from "./graph";
import { AliasLinks } from "./alias-links";
import { TargetList } from "./target-list";
import { strategyDescription, strategies } from "./strategies";
import { href } from "./policy";
import { policyFacts } from "./policy-facts";
import { AliasEditor } from "./alias-editor";

export function AliasContent({
  ctx,
  view,
}: Readonly<{ ctx: Context; view: View }>) {
  const { data, options, run, busy } = ctx;
  const del = useDeleteAlias({ request: options });
  const editable = canManage(data.role);
  const aliases = data.aliases ?? {};
  const name = recordId();
  const row = Object.hasOwn(aliases, name) ? aliases[name] : undefined;
  function actions(id: string, compact = false) {
    if (!editable)
      return (
        !compact &&
        aliasStatus(aliases[id]) === "Published" && (
          <OpenPlayground target={id} />
        )
      );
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
        add={editable ? "Add alias" : undefined}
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
          ...(editable
            ? [
                {
                  label: "Actions",
                  rowAction: true,
                  render: ([id]: [string, unknown]) => actions(id, true),
                },
              ]
            : []),
        ]}
      />
    );
  if (!editable && (view === "add" || view === "edit"))
    return <Link href="/aliases">View aliases</Link>;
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
              items={policyFacts(row, !!data.searxng_configured)}
            />
          </section>
        </div>
      </AliasSections>
      <CostSummary filters={{ alias: name, group: "role" }} showTop />
    </>
  );
}
