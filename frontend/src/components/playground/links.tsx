import { MessagesSquare } from "lucide-react";
import { Icon, Link } from "@/ui/atoms";
import {
  SimulationImageQuality,
  type SimulationImage,
} from "@/lib/api/generated";
import type { ImageSettings } from "../media/attachments";

// Only carry public target names and output settings between pages. Prompts,
// tokens and uploaded images must never end up in URLs or browser history.
function playgroundLink(target: string, image?: SimulationImage) {
  const params = new URLSearchParams({
    [image ? "imageTarget" : "target"]: target,
  });
  if (image?.size) params.set("size", image.size);
  if (image?.aspect_ratio) params.set("ratio", image.aspect_ratio);
  if (image?.quality) params.set("quality", image.quality);
  if (image?.source) params.set("source", "1");
  if (image?.references) params.set("refs", String(image.references));
  if (image?.mask) params.set("mask", "1");
  if (image?.preserve_unmasked) params.set("protect", "1");
  return "/playground?" + params.toString();
}

export function OpenPlayground({
  target,
  account,
  image,
  children = "Open Playground",
  variant = "secondary",
}: {
  target?: string;
  account?: string;
  image?: SimulationImage;
  children?: string;
  variant?: "primary" | "secondary";
}) {
  return (
    <Link
      variant={variant}
      href={
        account
          ? "/playground?sourceAccount=" + encodeURIComponent(account)
          : playgroundLink(target!, image)
      }
    >
      <Icon icon={MessagesSquare} />
      {children}
    </Link>
  );
}

export type PlaygroundDefaults = {
  image?: boolean;
  settings?: ImageSettings;
  scope?: string;
  target?: string;
  inputs?: {
    source: boolean;
    references: number;
    mask: boolean;
    preserve: boolean;
  };
};

export function playgroundDefaults(
  params: URLSearchParams,
): PlaygroundDefaults {
  const image = params.has("imageTarget");
  const account = params.get("sourceAccount");
  if (account && /^[a-zA-Z0-9_-]{1,48}$/.test(account))
    return { scope: account };
  const name = params.get(image ? "imageTarget" : "target") ?? "";
  if (
    name.length > 320 ||
    !/^[a-zA-Z0-9_-]{1,48}(?:\/[^/\s\x00-\x1f][^\x00-\x1f]{0,255})?$/.test(name)
  )
    return {};
  const size = params.get("size");
  const ratio = params.get("ratio");
  const quality = params.get("quality");
  const settings: ImageSettings = {};
  if (image && size && /^[1-9]\d{1,3}x[1-9]\d{1,3}$/.test(size))
    settings.size = size;
  else if (
    image &&
    ratio &&
    /^[1-9]\d{0,2}(\.\d{1,3})?:[1-9]\d{0,2}(\.\d{1,3})?$/.test(ratio)
  )
    settings.aspect_ratio = ratio;
  if (
    image &&
    quality &&
    quality !== "auto" &&
    Object.hasOwn(SimulationImageQuality, quality)
  )
    settings.quality =
      SimulationImageQuality[quality as keyof typeof SimulationImageQuality];
  const source = params.get("source") === "1";
  const mask = source && params.get("mask") === "1";
  const refs = params.get("refs") ?? "0";
  const references = /^[0-6]$/.test(refs) ? Number(refs) : 0;
  const count = Number(source) + Number(mask) + references;
  return {
    image,
    settings,
    target: name,
    ...(image &&
      !name.includes("/") &&
      count > 0 &&
      count <= 6 && {
        inputs: {
          source,
          mask,
          references,
          preserve: mask && !!settings.size && params.get("protect") === "1",
        },
      }),
  };
}
