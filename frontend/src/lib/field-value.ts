// Files and absent fields must not become "[object File]" or "null" in requests.
export function fieldText(
  value: FormDataEntryValue | null | undefined,
): string {
  return typeof value === "string" ? value : "";
}

// Saved requests can contain either numbers or their textual representations.
export function numericText(value: unknown): string {
  if (typeof value === "string") return value;
  return typeof value === "number" && Number.isFinite(value)
    ? String(value)
    : "";
}
