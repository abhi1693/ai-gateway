import type { AccountModel, Facts, LocalModel } from "@/lib/api/generated";
import { accounts, media, type CatalogContext, type Offer } from "./format";

export const features = {
  structured: "Structured output",
  reasoning: "Reasoning",
  edits: "Image editing",
  references: "Reference images",
  mask: "Edit mask",
  batch: "Batch",
  open_weights: "Open weights",
};
export type Filter = {
  service: string;
  task: string;
  input: string;
  output: string;
  feature: string;
  scope: string;
};
export const blank: Filter = {
  service: "",
  task: "",
  input: "",
  output: "",
  feature: "",
  scope: "",
};
export type Path = Pick<
  Facts,
  "operation" | "inputs" | "outputs" | keyof typeof features
>;

// The self-hosted adapters discover chat listings. Missing capability
// metadata must not imply support for a requested input or feature.
export function localPath(model: LocalModel): Path {
  return {
    operation: "chat",
    inputs: model.inputs ?? [],
    outputs: model.outputs ?? [],
    reasoning: model.reasoning,
    structured: model.structured,
  };
}

function matchesPath(p: Path, f: Filter) {
  return (
    (!f.task || p.operation === f.task) &&
    (!f.input || media(p.inputs).includes(f.input)) &&
    (!f.output || media(p.outputs).includes(f.output)) &&
    (!f.feature || p[f.feature as keyof typeof features] === true)
  );
}

export function matchLocal(model: LocalModel, f: Filter) {
  return (
    (!f.service || f.service === model.provider) &&
    f.scope !== "subscription" &&
    (f.scope !== "workspace" || model.enabled) &&
    matchesPath(localPath(model), f)
  );
}

export function paths(offer: Offer): Path[] {
  const all: Path[] = [offer.facts];
  for (const option of offer.media) {
    if (option.operation === offer.facts.operation) continue;
    all.push({
      operation: option.operation,
      inputs: option.image?.image_editing ? ["text", "image"] : ["text"],
      outputs: [option.operation],
      edits: option.image?.image_editing,
      references: option.image?.image_references,
      mask: option.image?.image_mask,
    });
  }
  return all;
}
function permitted(a: AccountModel, p: Path, filter: Filter) {
  if (!a.enabled || !a.operations.includes(p.operation)) return false;
  if (p.operation === "image") {
    if (
      filter.input === "image" &&
      !a.image?.image_editing &&
      !a.image?.image_references
    )
      return false;
  } else if (p.operation !== "video") {
    if (filter.input && a.inputs && !a.inputs.includes(filter.input))
      return false;
    if (filter.output && a.outputs && !a.outputs.includes(filter.output))
      return false;
  }
  switch (filter.feature) {
    case "structured":
      return a.structured !== false;
    case "reasoning":
      return a.reasoning !== false;
    case "edits":
      return a.image?.image_editing === true;
    case "references":
      return a.image?.image_references === true;
    case "mask":
      return a.image?.image_mask === true;
  }
  return true;
}
export type MatchingOffer = Offer & { matches: Path[]; listed: AccountModel[] };
export function match(
  ctx: CatalogContext,
  o: Offer,
  f: Filter,
): MatchingOffer[] {
  if (
    (f.service && f.service !== o.provider) ||
    f.scope === "local" ||
    (f.scope === "supported" && !o.implemented) ||
    (f.scope === "subscription" && o.channel !== "subscription") ||
    (f.scope === "api" && o.channel !== "api")
  )
    return [];
  if (
    (f.scope === "workspace" || f.scope === "supported") &&
    f.feature === "batch"
  )
    return [];
  const candidates = accounts(ctx, o);
  // All constraints must hold on one execution path, and (when requested)
  // on a single enabled account that offers that path.
  const matches = paths(o).filter(
    (p) =>
      matchesPath(p, f) &&
      (f.scope !== "workspace" || candidates.some((a) => permitted(a, p, f))),
  );
  if (!matches.length) return [];
  const listed = candidates.filter(
    (a) =>
      (!a.enabled && f.scope !== "workspace") ||
      matches.some((p) => permitted(a, p, f)),
  );
  return [{ ...o, matches, listed }];
}
