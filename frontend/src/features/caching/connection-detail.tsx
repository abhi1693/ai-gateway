import { MemoryStick, Pencil, Route } from "lucide-react";
import { canManage, type Context } from "@/features/workspace/context";
import {
  type ConnectionInfo,
  type WorkspaceCaching,
} from "@/lib/api/generated";
import { Badge, Link } from "@/ui/atoms";
import { DetailHeader, DetailList, DetailSection } from "@/ui/organisms/detail";
import { Activity } from "./activity";
import { CacheEntries } from "./cache-entries";
import { DeleteCache } from "./delete-cache";
import { MakeDefault } from "./make-default";
import { ClearCache } from "./clear-cache";
import { MemoryUsage } from "./memory-usage";
import { TestCache } from "./test-cache";
import { aliasHref, bytes, cacheHref, summarize } from "./policy";

export function ConnectionDetail({
  ctx,
  config,
  row,
}: Readonly<{
  ctx: Context;
  config: WorkspaceCaching;
  row: ConnectionInfo;
}>) {
  const editable = canManage(ctx.data.role);
  const local = row.id === "local",
    primary = row.id === config.connection_id;
  const used = Object.entries(ctx.data.aliases)
    .filter(([, alias]) => {
      const { policy: p, kept } = summarize(alias, ctx.data.aliases, config);
      return kept && p.connection === row.id && alias.published !== false;
    })
    .map(([name]) => name);
  function references(names: string[]) {
    return names.length ? (
      <span className="cache-links">
        {names.map((name) => (
          <Link
            key={name}
            href={editable ? aliasHref(name) : "/aliases/" + name}
          >
            {name}
          </Link>
        ))}
      </span>
    ) : (
      "None"
    );
  }
  const { driver, name, memory_mib, entry_kib } = row;
  const draft = { driver, name, memory_mib, entry_kib };
  function deletionReason() {
    if (row.aliases.length)
      return "Reassign explicit references before deleting this cache.";
    return primary
      ? "You can choose a replacement default when deleting this cache."
      : "No saved settings require this cache.";
  }
  return (
    <>
      <DetailHeader
        back={{ href: "/caching", label: "Caching" }}
        title={name}
        badge={
          <Badge muted={!row.available}>
            {row.available ? "Ready" : "Unavailable"}
          </Badge>
        }
        actions={
          editable && (
            <>
              {!local && (
                <Link href={cacheHref(row.id) + "/edit"} variant="secondary">
                  <Pencil />
                  Edit cache
                </Link>
              )}
              <MakeDefault ctx={ctx} config={config} row={row} />
              <ClearCache ctx={ctx} row={row} revision={config.revision} />
              <DeleteCache ctx={ctx} config={config} row={row} detail />
            </>
          )
        }
      >
        <span>
          {config.drivers.find((d) => d.key === driver)?.label ??
            "Unavailable driver"}
        </span>
        {primary && <span>Workspace default</span>}
      </DetailHeader>
      <div className="cache-view detail-stack">
        <div className="detail-layout">
          <DetailSection title="Storage" icon={MemoryStick}>
            <MemoryUsage row={row} />
            <DetailList
              items={[
                ["Entries", (row.usage.entries ?? 0).toLocaleString("en-US")],
                ["Maximum entry", bytes(row.entry_bytes)],
                ["After restart", "Entries cleared"],
              ]}
            />
            {editable && (
              <TestCache
                key={JSON.stringify(draft)}
                draft={draft}
                options={ctx.options}
                disabled={ctx.busy || !row.available}
              />
            )}
          </DetailSection>
          <DetailSection title="Alias usage" icon={Route}>
            <DetailList
              items={[
                ["Enabled aliases", references(used)],
                ["Explicit references", references(row.aliases)],
              ]}
            />
            {editable && (
              <>
                <p className="detail-note">{deletionReason()}</p>
                <div className="detail-foot">
                  <Link href="/caching/defaults/edit">Workspace defaults</Link>
                </div>
              </>
            )}
          </DetailSection>
        </div>
        {editable && <CacheEntries key={row.id} row={row} />}
        <Activity connections={[row]} />
      </div>
    </>
  );
}
