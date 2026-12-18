import { Image } from "@/ui/atoms";
import { Server } from "lucide-react";
import type { Context } from "./workspace";
import deepseek from "@lobehub/icons-static-svg/icons/deepseek-color.svg";
import groq from "@lobehub/icons-static-svg/icons/groq-text.svg";
import mistral from "@lobehub/icons-static-svg/icons/mistral-color.svg";
import openrouter from "@lobehub/icons-static-svg/icons/openrouter-color.svg";
import fireworks from "@lobehub/icons-static-svg/icons/fireworks-color.svg";
import typesafe from "@lobehub/icons-static-svg/icons/typesafeai.svg";
import together from "@lobehub/icons-static-svg/icons/together-color.svg";
import ollama from "@lobehub/icons-static-svg/icons/ollama.svg";
import vllm from "@lobehub/icons-static-svg/icons/vllm-color.svg";
import lmstudio from "@lobehub/icons-static-svg/icons/lmstudio.svg";
import openai from "@lobehub/icons-static-svg/icons/openai.svg";
import gemini from "@lobehub/icons-static-svg/icons/gemini-color.svg";
import xai from "@lobehub/icons-static-svg/icons/xai.svg";
const icons: Record<string, { src: string }> = {
  openai,
  gemini,
  xai,
  deepseek,
  groq,
  mistral,
  openrouter,
  fireworks,
  together,
  typesafe,
  ollama,
  vllm,
  lmstudio,
};
export function ProviderIcon({ id }: { id: string }) {
  return (
    <span className="provider-icon">
      {Object.hasOwn(icons, id) ? (
        <Image width="29" height="29" alt="" src={icons[id].src} />
      ) : (
        <Server />
      )}
    </span>
  );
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
