import type { Context } from "@/components/workspace/context";

function authentication(provider: Context["data"]["providers"][string]) {
  if (provider.oauth) return { auth: "OAuth", kind: "oauth" } as const;
  if (provider.has_key) return { auth: "API key", kind: "api_key" } as const;
  return { auth: "No key", kind: "keyless" } as const;
}

export function getConnections(data: Context["data"]) {
  const entries = Object.entries(data.providers);
  return [
    ...data.subscriptions.map((name) => ({
      name,
      id: "openai",
      brand: "OpenAI",
      auth: "OAuth · ChatGPT",
      kind: "oauth" as const,
    })),
    ...entries.map(([name, p]) => ({
      name,
      id: p.provider_id,
      brand: p.provider_name,
      ...authentication(p),
    })),
    ...data.managed_accounts.map((name) => ({
      name,
      id: "openai",
      brand: "OpenAI",
      auth: "Operator managed",
      kind: "managed" as const,
    })),
  ];
}

export type Connection = ReturnType<typeof getConnections>[number];

export const subscription = (c: Connection) =>
  c.kind === "oauth" && c.id === "openai";

export const source = (c: Connection) =>
  subscription(c) || c.kind === "managed" ? "codex" : "provider";

export const href = (c: Connection) =>
  "/providers/connections/" + source(c) + "-" + c.name;
