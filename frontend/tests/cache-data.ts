import type {
  CacheRevision,
  TestResult,
  ConnectionID,
  Purged,
  AccountCaching,
  CachedAnswer,
  CachedEntry,
  CachePage,
  ConnectionInfo,
  WorkspaceCaching,
} from "@/lib/api/generated";

const now = Math.floor(Date.now() / 1000);

export const secondaryId = "b".repeat(32);
export function connection(
  fields: Partial<ConnectionInfo> = {},
): ConnectionInfo {
  return {
    id: "local",
    name: "Local",
    driver: "memory",
    available: true,
    memory_mib: 64,
    entry_kib: 512,
    capacity_bytes: 64 * 1024 * 1024,
    entry_bytes: 512 * 1024,
    activity: {},
    usage: {},
    aliases: [],
    ...fields,
  };
}

export function config(
  fields: Partial<WorkspaceCaching> = {},
): WorkspaceCaching {
  const defaults = { memory_mib: 64, entry_kib: 512 };
  return {
    account: {},
    defaults: {},
    revision: 7,
    account_revision: 4,
    connection_id: "local",
    gateway: {
      response_cache_max_bytes: 256 * 1024 * 1024,
      response_cache_max_entry_bytes: 512 * 1024,
    },
    connections: [connection(), connection({ id: secondaryId, name: "Docs" })],
    drivers: [
      {
        key: "memory",
        label: "Memory",
        fields: ["memory_mib", "entry_kib"],
        capabilities: [],
        defaults,
        maximum: { memory_mib: 256, entry_kib: 512 },
      },
    ],
    ...fields,
  };
}

export function accountCaching(): AccountCaching {
  return { gateway: config().gateway, revision: 4, defaults: {} };
}

export function entries(count: number): CachedEntry[] {
  return Array.from({ length: count }, (_, index) => ({
    requested: index === 0 ? "draft" : "main/fast",
    connection: "main",
    model: "fast",
    created: now - index,
    expires: now + 300 - index,
    hits: index,
    size_bytes: 1024,
    trace_id: (index + 1).toString(16).padStart(32, "0"),
    streaming: index === 0,
    chat_id: index === 0 ? "c".repeat(32) : null,
    turn: index === 0 ? 1 : null,
  }));
}

export function list(items: CachedEntry[], query: URLSearchParams): CachePage {
  const offset = Number(query.get("offset"));
  const limit = Number(query.get("limit"));
  const matching = items.filter((e) =>
    e.requested.includes(query.get("search") ?? ""),
  );
  return {
    total: matching.length,
    items: matching.slice(offset, offset + limit),
  };
}

export const answers = (...values: string[]): CachedAnswer => ({
  answers: values,
});

export const revision = (revision: number): CacheRevision => ({ revision });
export const connected = (id: string): ConnectionID => ({ id });
export const purged = (removed: number): Purged => ({ removed });
export const tested = (ok: boolean): TestResult => ({ ok, duration_ms: 0 });
