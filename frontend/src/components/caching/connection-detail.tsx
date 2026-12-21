import { MemoryStick, Pencil, Route, Unplug } from "lucide-react";
import type { Context } from "@/components/workspace/context";
import {
  disconnectCache,
  type ConnectionInfo,
  type WorkspaceCaching,
} from "@/lib/api/generated";
import { replacePage } from "@/lib/navigation";
import { Badge, Link } from "@/ui/atoms";
import { Confirm } from "@/ui/organisms/confirm";
import { DetailHeader, DetailList, DetailSection } from "@/ui/templates/detail";
import { Activity } from "./activity";
import { ClearCache } from "./clear-cache";
import { MemoryUsage } from "./memory-usage";
import { TestCache } from "./test-cache";
import { aliasHref, bytes, cacheHref, summarize } from "./policy";

export function ConnectionDetail({
  ctx,
  config,
  row,
}: {
  ctx: Context;
  config: WorkspaceCaching;
  row: ConnectionInfo;
}) {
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
          <Link key={name} href={aliasHref(name)}>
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
  const blocked = primary || row.aliases.length > 0;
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
          <>
            {!local && (
              <Link href={cacheHref(row.id) + "/edit"} variant="secondary">
                <Pencil />
                Edit cache
              </Link>
            )}
            <ClearCache ctx={ctx} row={row} revision={config.revision} />
            {!local && (
              <Confirm
                busy={ctx.busy || blocked}
                title={"Disconnect " + name + "?"}
                label="Disconnect"
                icon={<Unplug />}
                action={() =>
                  ctx.run(async () => {
                    await disconnectCache(
                      row.id,
                      { revision: config.revision },
                      ctx.options,
                    );
                    replacePage("/caching");
                  }, "Cache disconnected.")
                }
              >
                Remove {name} and all its cached responses from this workspace.
                This cannot be undone.
              </Confirm>
            )}
          </>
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
            <TestCache
              key={JSON.stringify(draft)}
              draft={draft}
              options={ctx.options}
              disabled={ctx.busy || !row.available}
            />
          </DetailSection>
          <DetailSection title="Alias usage" icon={Route}>
            <DetailList
              items={[
                ["Enabled aliases", references(used)],
                ["Explicit references", references(row.aliases)],
              ]}
            />
            <p className="detail-note">
              {local
                ? "The gateway manages the Local cache."
                : blocked
                  ? "Reassign the default and all explicit references, including disabled aliases, before disconnecting."
                  : "No saved settings require this cache."}
            </p>
            <div className="detail-foot">
              <Link href="/caching/defaults">Workspace defaults</Link>
            </div>
          </DetailSection>
        </div>
        <Activity connections={[row]} />
      </div>
    </>
  );
}
