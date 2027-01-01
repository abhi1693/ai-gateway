import type {
  Facts,
  LocalModel,
  ModelRegistry,
  Price,
  PublishedOffering,
  RegisteredModel,
  WorkspaceCatalog,
  WorkspaceInfo,
} from "@/lib/api/generated";

export type CatalogContext = {
  registry: ModelRegistry;
  localModels?: LocalModel[];
  workspace?: WorkspaceInfo;
  inventory?: WorkspaceCatalog;
};
export type Offer = PublishedOffering;
export type Model = RegisteredModel;
export const operations: Record<Facts["operation"], string> = {
  chat: "Chat",
  decision: "Decisions",
  image: "Image generation",
  video: "Video generation",
  speech: "Text to speech",
  transcription: "Transcription",
  realtime: "Realtime conversation",
  audio: "Audio generation",
  embedding: "Embeddings",
  reranking: "Reranking",
  extraction: "Document extraction",
  moderation: "Moderation",
};
const formats: Record<string, string> = {
  text: "Text",
  image: "Image",
  video: "Video",
  audio: "Audio",
  file: "File",
  "application/pdf": "PDF",
  embedding: "Vector",
  decision: "Decision",
  scores: "Scores",
};
export const format = (s: string) =>
  formats[s] ?? s.split("/").at(-1)?.toUpperCase() ?? s;
export const distinct = (values: string[]) => Array.from(new Set(values));
const order = [
  "text",
  "image",
  "audio",
  "video",
  "file",
  "embedding",
  "scores",
  "decision",
];
export const media = (values: string[]) =>
  distinct(
    values.map((v) =>
      v.startsWith("application/") ? "file" : v.split("/")[0],
    ),
  ).sort((a, b) => order.indexOf(a) - order.indexOf(b));
export function access(o: Offer) {
  if (o.channel === "subscription") return "Subscription";
  return o.facts.tier ? "API · " + o.facts.tier : "API";
}
export const providerName = (ctx: CatalogContext, id: string) =>
  ctx.registry.providers.find((p) => p.id === id)?.name ?? id;
export function page(
  ctx: CatalogContext,
  type: "models" | "providers",
  id?: string,
) {
  const base = "/" + type;
  if (!id) return base;
  return base + (ctx.workspace && type === "models" ? "/catalog/" : "/") + id;
}
export const accounts = (ctx: CatalogContext, o: Offer) =>
  ctx.inventory?.accounts[o.id] ?? [];
export const usd = (v: number) =>
  v.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 7,
  });
export const number = (v: number) => v.toLocaleString("en-US");
export function units(rate: Price) {
  if (rate.unit === "character") return "1M characters";
  if (rate.unit === "search") return "1K searches";
  return rate.unit && rate.unit !== "token" ? rate.unit : "1M tokens";
}
export function textRate(o: Offer, direction: "input" | "output") {
  return pricesFor(o).find(
    (p) =>
      !p.variable &&
      !p.starts &&
      !p.ends &&
      p.min_context == null &&
      p.max_context == null &&
      !p.tier &&
      !p.resolution &&
      !p.quality &&
      p.direction === direction &&
      (!p.medium || p.medium === "text") &&
      (!p.unit || p.unit === "token"),
  );
}
export function pricesFor(o: Offer) {
  return o.public_prices?.rates ?? o.facts.prices ?? [];
}

export function retirementLabel(offers: Offer[]) {
  const retired = offers.filter((o) => o.catalog?.status === "retired").length;
  if (retired)
    return retired === offers.length ? "Retired" : "Some listings retired";
  const scheduled = offers.filter(
    (o) => o.catalog?.retirement || o.facts.retirement,
  ).length;
  if (scheduled)
    return scheduled === offers.length
      ? "Scheduled for retirement"
      : "Some listings retiring";
  const deprecated = offers.filter(
    (o) => o.catalog?.status === "deprecated",
  ).length;
  if (deprecated)
    return deprecated === offers.length
      ? "Deprecated"
      : "Some listings deprecated";
  return "";
}
export const reviewed = (iso: string) =>
  new Date(
    iso + (iso.length === 7 ? "-01" : "") + "T00:00:00Z",
  ).toLocaleDateString("en-US", {
    timeZone: "UTC",
    month: "short",
    day: iso.length === 7 ? undefined : "numeric",
    year: "numeric",
  });
export const shortDate = (unix: number) =>
  new Date(unix * 1000).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
