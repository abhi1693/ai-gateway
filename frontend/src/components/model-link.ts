// Model IDs may contain slashes. A single URL-safe segment encodes the provider and ID.
export function modelKey(provider: string, name: string) {
  return btoa(
    String.fromCodePoint(
      ...new TextEncoder().encode(JSON.stringify([provider, name])),
    ),
  )
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replaceAll("=", "");
}
