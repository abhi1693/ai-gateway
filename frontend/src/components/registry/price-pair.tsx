"use client";

import type { MatchingOffer } from "./filters";
import { distinct, textRate, usd, units } from "./format";

function rate(o: MatchingOffer) {
  if (!o.matches.some((p) => p.operation === o.facts.operation)) return;
  const { operation, prices = [] } = o.facts;
  if (!prices.length) return;
  if (
    operation === "chat" ||
    operation === "embedding" ||
    operation === "decision"
  ) {
    const input = textRate(o, "input"),
      output = textRate(o, "output");
    if (input)
      return {
        amount:
          usd(input.usd) +
          (output ? " / " + usd(output.usd) : "") +
          (input.variable || output?.variable ? "*" : ""),
        unit: output ? "in / out per 1M tokens" : "per 1M input tokens",
      };
  }
  const primary =
    prices.find(
      (p) =>
        (operation === "audio" || operation === "realtime") &&
        p.medium === "audio" &&
        p.direction === "output",
    ) ??
    prices.find((p) => p.medium === "audio" && operation === "transcription") ??
    prices.find((p) => p.direction === "output") ??
    prices[0];
  const unit = units(primary);
  const amount = usd(primary.usd) + (primary.variable ? "*" : "");
  return {
    amount,
    unit:
      unit === "1M tokens"
        ? "per 1M " +
          (primary.medium ?? "text") +
          " " +
          primary.direction +
          " tokens"
        : "per " + unit,
  };
}

export function PricePair({ offers }: Readonly<{ offers: MatchingOffer[] }>) {
  const api = offers.filter((o) => o.channel === "api");
  if (!api.length) return <>Subscription</>;
  const known = api.flatMap((o) => {
    const v = rate(o);
    return v ? [v] : [];
  });
  if (!known.length) return <>—</>;
  const prices = distinct(known.map((v) => v.amount + v.unit));
  if (prices.length > 1) return <>Varies by listing</>;
  return (
    <span className="catalog-rate">
      {known[0].amount}
      <small>
        {known[0].unit}
        {known.length !== api.length ? " · partial" : ""}
      </small>
    </span>
  );
}
