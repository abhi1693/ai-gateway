import { organizationHref } from "@/lib/navigation";
import {
  ChevronRight,
  Database,
  MemoryStick,
  Pencil,
  Settings2,
  ShieldCheck,
  SlidersHorizontal,
} from "lucide-react";
import { canManage, type Context } from "@/features/workspace/context";
import type { WorkspaceCaching } from "@/lib/api/generated";
import { Badge, Link } from "@/ui/atoms";
import { DetailSection } from "@/ui/organisms/detail";
import { Activity } from "./activity";
import { AliasTable } from "./alias-table";
import { DeleteCache } from "./delete-cache";
import { MakeDefault } from "./make-default";
import { ClearCache } from "./clear-cache";
import { MemoryUsage } from "./memory-usage";
import {
  bytes,
  cacheHref,
  connectionName,
  duration,
  modes,
  policies,
  sourceOf,
  workspace,
} from "./policy";

export function Overview({
  ctx,
  config,
}: Readonly<{
  ctx: Context;
  config: WorkspaceCaching;
}>) {
  const editable = canManage(ctx.data.role);
  const current = workspace(config);
  const exact = current.mode === "exact";
  const size = config.connections.reduce((n, c) => n + (c.usage.size ?? 0), 0);
  return (
    <div className="cache-view detail-stack">
      <DetailSection
        title="Workspace defaults"
        icon={SlidersHorizontal}
        action={
          editable && (
            <Link variant="secondary" href="/caching/defaults/edit">
              <Pencil />
              Edit defaults
            </Link>
          )
        }
      >
        <div className="cache-stats">
          <div>
            <small>Response caching</small>
            <strong>{policies[current.response.value]}</strong>
            <small>{sourceOf(current.response)}</small>
          </div>
          <div>
            <small>Reuse mode</small>
            <strong>{modes[current.mode]}</strong>
            <small>
              {exact ? "Includes deduplication" : "No stored responses"}
            </small>
          </div>
          <div>
            <small>Default cache</small>
            <strong>{connectionName(config)}</strong>
            <small>
              {exact
                ? "Expires after " + duration(current.ttl)
                : "Unused in this mode"}
            </small>
          </div>
          <div>
            <small>Provider prompt caching</small>
            <strong>{policies[current.prompt.value]}</strong>
            <small>{sourceOf(current.prompt)}</small>
          </div>
        </div>
        <div className="detail-foot">
          <small>
            <ShieldCheck />
            Responses stay isolated by workspace and API token.
          </small>
          <Link href={organizationHref("/caching")}>
            Account defaults <ChevronRight />
          </Link>
        </div>
      </DetailSection>
      <DetailSection
        title="Cache connections"
        icon={Database}
        action={<span>{bytes(size)} used in this workspace</span>}
      >
        {config.connections.map((c) => (
          <div className="cache-row" key={c.id}>
            <div className="cache-identity">
              <span className="cache-icon">
                <MemoryStick />
              </span>
              <div>
                <div className="cache-links">
                  <Link href={cacheHref(c.id)}>{c.name}</Link>
                  {c.id === config.connection_id && <Badge>Default</Badge>}
                  {!c.available && <Badge muted>Unavailable</Badge>}
                </div>
                <small>
                  {config.drivers.find((d) => d.key === c.driver)?.label ??
                    "Driver unavailable"}
                </small>
              </div>
            </div>
            <MemoryUsage row={c} />
            <div>
              <strong>{(c.usage.entries ?? 0).toLocaleString("en-US")}</strong>
              <small>Entries</small>
            </div>
            {editable && (
              <div className="actions">
                <Link
                  href={cacheHref(c.id)}
                  aria-label={"Manage " + c.name}
                  variant="secondary"
                >
                  <Settings2 />
                  Manage
                </Link>
                <MakeDefault ctx={ctx} row={c} config={config} />
                <ClearCache
                  ctx={ctx}
                  row={c}
                  revision={config.revision}
                  compact
                />
                <DeleteCache ctx={ctx} row={c} config={config} />
              </div>
            )}
          </div>
        ))}
        {config.connections.length > 1 && (
          <div className="detail-foot">
            <small>Restarting this router clears stored responses.</small>
            {editable && <ClearCache ctx={ctx} revision={config.revision} />}
          </div>
        )}
      </DetailSection>
      <AliasTable ctx={ctx} config={config} />
      <Activity connections={config.connections} />
    </div>
  );
}
