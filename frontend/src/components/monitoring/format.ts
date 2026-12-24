import type { Job } from "@/lib/api/generated";

export const number = (value?: number | null) =>
  value == null
    ? "Unknown"
    : value.toLocaleString(undefined, { maximumFractionDigits: 1 });

export function ms(value?: number | null) {
  if (value == null) return "Unknown";
  if (value < 1000) return number(value) + " ms";
  return (
    (value / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 }) +
    " s"
  );
}

export const date = (unix: number) =>
  new Date(unix * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "medium",
  });

export const usd = (value?: number | null) =>
  value == null
    ? "Unknown"
    : value.toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: 8,
      });

export const label = (s: string) =>
  s.replaceAll("_", " ").replace(/^./, (v) => v.toUpperCase());

export function rating(j: Job) {
  if (j.accepted == null) return "Unrated";
  return j.accepted ? "Accepted" : "Rejected";
}
