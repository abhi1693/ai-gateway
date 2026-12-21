import type { Context } from "@/components/workspace/context";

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
      auth: p.oauth ? "OAuth" : p.has_key ? "API key" : "No key",
      kind: p.oauth
        ? ("oauth" as const)
        : p.has_key
          ? ("api_key" as const)
          : ("keyless" as const),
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
