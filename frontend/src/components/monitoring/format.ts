import type { Job } from "@/lib/api/generated";

export const number = (value?: number | null) =>
  value == null
    ? "Unknown"
    : value.toLocaleString(undefined, { maximumFractionDigits: 1 });

export const ms = (value?: number | null) =>
  value == null
    ? "Unknown"
    : value >= 1000
      ? (value / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 }) +
        " s"
      : number(value) + " ms";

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

export const rating = (j: Job) =>
  j.accepted == null ? "Unrated" : j.accepted ? "Accepted" : "Rejected";
