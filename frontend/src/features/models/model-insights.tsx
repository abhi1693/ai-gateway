import { Disclosure } from "@/ui/molecules/disclosure";
import { Rates } from "@/features/costs/rates/rates";
import { useState } from "react";
import { Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { Insight } from "@/lib/api/generated";
import { Activity, SlidersHorizontal } from "lucide-react";
import {
  DetailList,
  DetailSection,
  type DetailItem,
} from "@/ui/organisms/detail";
import { imageSummary } from "@/lib/image-features";
import { display, usd, fields } from "./specifications";
import { ProviderSpecifications } from "./provider-specifications";
import { RetirementNotice } from "@/features/registry/retirement-notice";

import { date } from "@/ui/date";

function specifications(info: Insight) {
  const items: DetailItem[] = [];
  for (const [key, label] of Object.entries(fields)) {
    const value = info.values[key];
    if (value == null) continue;
    items.push([
      label,
      <span key={key}>
        {key.endsWith("_usd") ? usd(value) : display(value)}
        {info.sources[key] && <small>{info.sources[key]}</small>}
      </span>,
    ]);
  }
  for (const kind of ["input", "output"]) {
    const modes = Object.keys(info.values).filter(
      (k) => k.startsWith(kind + "_") && info.values[k] === true,
    );
    if (modes.length)
      items.push([
        kind === "input" ? "Input formats" : "Output formats",
        <span key={kind}>
          {modes.map((k) => k.slice(kind.length + 1)).join(", ")}
          <small>
            {[
              ...new Set(modes.map((k) => info.sources[k]).filter(Boolean)),
            ].join(", ")}
          </small>
        </span>,
      ]);
  }
  const image = info.image_profile;
  if (image)
    items.push(
      ["Image capabilities", imageSummary(image)],
      [
        "Size or aspect ratio",
        image.image_aspect_ratios?.join(", ") ||
          image.image_sizes.map((s) => s.replace("x", " × ")).join(", ") ||
          "Model default",
      ],
      [
        "Image output formats",
        image.image_output_formats?.join(", ").toUpperCase() || "Model default",
      ],
      ["Image quality", image.image_qualities.join(", ") || "Model default"],
      [
        "Input images",
        (image.image_max_inputs ?? 0) > 0
          ? (image.image_min_inputs ?? 0) +
            "–" +
            image.image_max_inputs +
            " including the source"
          : "Text only",
      ],
    );
  if (info.reasoning_efforts)
    items.push([
      "Reasoning levels",
      info.reasoning_efforts.join(", ") || "No explicit levels",
    ]);
  return items;
}

export function ModelInsights({
  info,
  requests,
}: Readonly<{
  info?: Insight;
  requests: string;
}>) {
  const [period, setPeriod] = useState("24h");
  const stats = info?.windows[period];
  const items = info ? specifications(info) : [];
  const endpoints = Object.entries(info?.endpoints ?? {});
  const updated = Object.entries(info?.times ?? {});
  const renderDetails = () => {
    if (items.length) return <DetailList items={items} />;
    return !info?.public_prices && !info?.catalog ? (
      <p className="detail-note">No specifications reported for this model.</p>
    ) : null;
  };
  return (
    <>
      <DetailSection
        title="Specifications"
        icon={SlidersHorizontal}
        action={
          info?.model_id && (
            <Link href={"/models/catalog/" + info.model_id}>
              Model specifications
            </Link>
          )
        }
      >
        {info?.stale.length ? (
          <p className="detail-note">
            Stale data from {info.stale.join(", ")}.
          </p>
        ) : null}
        {info?.catalog && <RetirementNotice listing={info.catalog} />}
        {renderDetails()}
        {info?.catalog && <ProviderSpecifications listing={info.catalog} />}
        {info?.public_prices && (
          <Disclosure
            className="detail-more"
            summary={<>Public rates · {info.public_prices.source}</>}
          >
            <Rates rates={info.public_prices.rates} />
          </Disclosure>
        )}
        {info?.tier_prices?.map((table) => (
          <Disclosure
            key={table.source}
            className="detail-more"
            summary={<>Additional service tiers · {table.source}</>}
          >
            <Rates rates={table.rates} />
          </Disclosure>
        ))}
        {info?.overrides?.rates?.length ? (
          <Disclosure
            className="detail-more"
            summary={<>Private rates · {info.overrides.rates.length}</>}
          >
            <Rates rates={info.overrides.rates} />
          </Disclosure>
        ) : null}
        {info?.subscription && (
          <p className="detail-note">
            Subscription usage counts against the account quota.
          </p>
        )}
        {updated.length > 0 && (
          <small className="detail-updated">
            Last updated ·{" "}
            {updated.map(([source, at]) => source + " " + date(at)).join(" · ")}
          </small>
        )}
        {endpoints.length > 0 && (
          <Disclosure
            className="detail-more"
            summary={<>OpenRouter endpoint comparisons · {endpoints.length}</>}
          >
            <p className="detail-note">
              External observations over 30 minutes. These rates apply through
              OpenRouter.
            </p>
            {endpoints.map(([name, v]) => (
              <section key={name}>
                <h3>{name}</h3>
                <DetailList
                  items={[
                    [
                      "Input / output per 1M",
                      usd(v.input_usd) + " / " + usd(v.output_usd),
                    ],
                    ["Uptime", display(v.uptime_30m, "%")],
                    ["Median latency", display(v.latency_p50, " s")],
                    [
                      "Median throughput",
                      display(v.throughput_p50, " tokens/s"),
                    ],
                  ]}
                />
              </section>
            ))}
          </Disclosure>
        )}
      </DetailSection>
      <DetailSection
        title="Workspace performance"
        icon={Activity}
        action={
          <div className="detail-actions">
            <Link href={requests}>View requests</Link>
            {info && (
              <Select
                aria-label="Measurement window"
                value={period}
                onChange={(e) => setPeriod(e.target.value)}
              >
                {["5m", "1h", "24h", "7d", "30d"].map((p) => (
                  <option key={p}>{p}</option>
                ))}
              </Select>
            )}
          </div>
        }
      >
        {stats ? (
          <>
            <DetailList
              className="detail-metrics"
              items={[
                ["Requests", display(stats.requests)],
                ["Successful", display(stats.success_pct, "%")],
                ["Mean duration", display(stats.duration_ms, " ms")],
                ["First token", display(stats.first_ms, " ms")],
              ]}
            />
            <Disclosure
              className="detail-more"
              summary="Latency and token usage"
            >
              <DetailList
                items={[
                  [
                    "Mean time before dispatch",
                    display(stats.dispatch_ms, " ms"),
                  ],
                  [
                    "Output per second",
                    display(stats.output_per_second, " tokens"),
                  ],
                  ["Rate limited", display(stats.limited)],
                  ["Timeouts", display(stats.timeouts)],
                  [
                    "Reported input / output",
                    display(stats.input_tokens) +
                      " / " +
                      display(stats.output_tokens),
                  ],
                  [
                    "Structured output validity",
                    display(stats.structured_valid_pct, "%"),
                  ],
                  [
                    "Checked / invalid / unchecked",
                    [stats.checked, stats.invalid, stats.unchecked]
                      .map((v) => display(v))
                      .join(" / "),
                  ],
                ]}
              />
              <p className="detail-note">
                Throughput includes request overhead. View costs for historical
                charges and pricing coverage.
              </p>
            </Disclosure>
          </>
        ) : (
          <p className="detail-note">
            {info
              ? "No requests recorded in this window."
              : "Performance data is unavailable."}
          </p>
        )}
      </DetailSection>
    </>
  );
}
