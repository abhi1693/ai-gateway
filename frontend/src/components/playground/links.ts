export type PlaygroundDefaults = {
  image?: boolean;
  scope?: string;
  target?: string;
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
    !/^[a-zA-Z0-9_-]{1,48}(?:\/[^/\s\x00-\x08\x0e-\x1f][^\x00-\x1f]{0,255})?$/.test(
      name,
    )
  )
    return {};
  return { image, target: name };
}
