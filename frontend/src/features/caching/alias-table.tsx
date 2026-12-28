import { Pencil, Route } from "lucide-react";
import { canManage, type Context } from "@/features/workspace/context";
import type { WorkspaceCaching } from "@/lib/api/generated";
import { Badge, Link } from "@/ui/atoms";
import { DetailSection } from "@/ui/organisms/detail";
import { Table } from "@/ui/organisms/table";
import { ClearCache } from "./clear-cache";
import {
  aliasHref,
  connectionName,
  duration,
  modes,
  summarize,
} from "./policy";

export function AliasTable({
  ctx,
  config,
}: Readonly<{
  ctx: Context;
  config: WorkspaceCaching;
}>) {
  const editable = canManage(ctx.data.role);
  const aliases = ctx.data.aliases;
  const rows = Object.entries(aliases).map(([name, alias]) => ({
    name,
    alias,
    ...summarize(alias, aliases, config),
  }));
  const uniform = rows.filter((r) => !r.varies);
  const exact = uniform.filter((r) => r.kept).length;
  const live = uniform.filter((r) => r.policy.response && !r.kept).length;
  return (
    <DetailSection
      title="Aliases"
      icon={Route}
      action={
        rows.length ? (
          <span>
            {exact} exact · {live} deduplication only ·{" "}
            {uniform.length - exact - live} off
            {rows.length > uniform.length &&
              " · " + (rows.length - uniform.length) + " mixed"}
          </span>
        ) : (
          editable && <Link href="/aliases/add">Add alias</Link>
        )
      }
    >
      <Table
        label="Alias cache settings"
        rows={rows}
        empty="No aliases yet."
        compact={rows.length <= 10}
        rowId={(r) => r.name}
        columns={[
          {
            label: "Alias",
            value: (r) => r.name,
            render: (r) => (
              <>
                <Link
                  href={editable ? aliasHref(r.name) : "/aliases/" + r.name}
                >
                  {r.name}
                </Link>
                {r.alias.enabled === false ? (
                  <small>Disabled</small>
                ) : (
                  r.alias.published === false && <small>Internal</small>
                )}
              </>
            ),
          },
          {
            label: "Responses",
            value: (r) => {
              if (r.varies) return "Varies by target";
              if (r.policy.response) return modes[r.policy.mode];
              return "Off";
            },
          },
          {
            label: "Cache",
            value: (r) =>
              r.kept ? connectionName(config, r.policy.connection) : "—",
          },
          {
            label: "Lifetime",
            value: (r) => (r.kept && !r.varies ? duration(r.policy.ttl) : "—"),
          },
          {
            label: "Prompt reuse",
            render: (r) =>
              r.promptVaries ? (
                "Varies by target"
              ) : (
                <Badge muted={!r.policy.prompt}>
                  {r.policy.prompt ? "On" : "Off"}
                </Badge>
              ),
          },
          ...(editable
            ? [
                {
                  label: "Actions",
                  rowAction: true,
                  render: (r: (typeof rows)[number]) => (
                    <div className="actions">
                      <Link
                        aria-label={"Edit caching for " + r.name}
                        href={aliasHref(r.name)}
                        variant="quiet"
                      >
                        <Pencil />
                        Edit
                      </Link>
                      <ClearCache
                        ctx={ctx}
                        alias={r.name}
                        revision={config.revision}
                        compact
                      />
                    </div>
                  ),
                },
              ]
            : []),
        ]}
      />
    </DetailSection>
  );
}
