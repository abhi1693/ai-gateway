import { RateEditor, readRates, Rates } from "./costs/rates";
import { useState } from "react";
import { Button, Input, Label, Link, Select } from "@/ui/atoms";
import {
  useSaveModelMetadata,
  type Insight,
  type Overrides,
} from "@/lib/api/generated";
import { Panel, type Context } from "./workspace";
import { Activity, SlidersHorizontal } from "lucide-react";
import {
  DetailList,
  DetailSection,
  type DetailItem,
} from "@/ui/templates/detail";
import { imageSummary } from "./image-features";

export function display(value?: number | boolean | null, unit = "") {
  if (value == null) return "—";
  if (typeof value === "boolean") return value ? "Supported" : "Unsupported";
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 }) + unit;
}
function usd(value?: number | boolean) {
  return typeof value === "number"
    ? "$" + value.toLocaleString("en-US", { maximumFractionDigits: 10 })
    : "—";
}
export function price(info?: Insight) {
  if (info?.subscription) return "Subscription";
  if (!info) return "—";
  if (
    info.values.request_usd &&
    info.values.input_usd === 0 &&
    info.values.output_usd === 0
  )
    return usd(info.values.request_usd) + " / request";
  if (info.values.input_usd == null && info.values.output_usd == null)
    return info.public_prices ? "Tiered" : "—";
  return usd(info.values.input_usd) + " / " + usd(info.values.output_usd);
}
const date = (at: number) =>
  new Date(at * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
const fields = {
  context: "Context tokens",
  input: "Max input tokens",
  output: "Max output tokens",
  input_usd: "Input / 1M",
  output_usd: "Output / 1M",
  cache_read_usd: "Cache read / 1M",
  cache_write_usd: "Cache write / 1M",
  request_usd: "Request fee",
  structured_outputs: "Structured output",
  web_search: "Web search",
  reasoning: "Reasoning",
  streaming: "Streaming",
  intelligence_index: "Intelligence index",
  coding_agent_index: "Coding agent index",
  decision_index: "Decision index",
};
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
}: {
  info?: Insight;
  requests: string;
}) {
  const [period, setPeriod] = useState("24h");
  const stats = info?.windows[period];
  const items = info ? specifications(info) : [];
  const endpoints = Object.entries(info?.endpoints ?? {});
  const updated = Object.entries(info?.times ?? {});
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
        {items.length ? (
          <DetailList items={items} />
        ) : !info?.public_prices ? (
          <p className="detail-note">
            No specifications reported for this model.
          </p>
        ) : null}
        {info?.public_prices && (
          <details className="detail-more">
            <summary>Public rates · {info.public_prices.source}</summary>
            <Rates rates={info.public_prices.rates} />
          </details>
        )}
        {info?.overrides?.rates?.length ? (
          <details className="detail-more">
            <summary>Private rates · {info.overrides.rates.length}</summary>
            <Rates rates={info.overrides.rates} />
          </details>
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
          <details className="detail-more">
            <summary>
              OpenRouter endpoint comparisons · {endpoints.length}
            </summary>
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
          </details>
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
              metrics
              items={[
                ["Requests", display(stats.requests)],
                ["Successful", display(stats.success_pct, "%")],
                ["Mean duration", display(stats.duration_ms, " ms")],
                ["First token", display(stats.first_ms, " ms")],
              ]}
            />
            <details className="detail-more">
              <summary>Latency and token usage</summary>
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
            </details>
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
export function MetadataForm({
  ctx,
  info,
  provider,
  model,
}: {
  ctx: Context;
  info: Insight;
  provider: string;
  model: string;
}) {
  const save = useSaveModelMetadata({ request: ctx.options });
  const keys: Exclude<keyof Overrides, "rates">[] = info.subscription
    ? ["context", "output"]
    : ["context", "output", "input_usd", "output_usd"];
  return (
    <Panel title="Metadata overrides">
      <p>
        Enter limits in tokens and prices in USD per million tokens. Leave a
        field empty to use the source value. These settings only affect this
        provider account’s estimates, admission quotes and displayed limits.
      </p>
      <form
        key={JSON.stringify(info.overrides)}
        onSubmit={(e) => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          const values: Overrides = {};
          for (const k of keys) {
            const v = form.get(k);
            if (v) values[k] = Number(v);
          }
          const rates = readRates(form);
          if (rates.length) values.rates = rates;
          void ctx.run(
            () =>
              save.mutateAsync({
                name: provider,
                data: { model, revision: ctx.data.revision, values },
              }),
            "Metadata updated.",
          );
        }}
      >
        {keys.map((k) => (
          <Label key={k}>
            {fields[k]}
            <Input
              name={k}
              type="number"
              min={k.endsWith("_usd") ? 0 : 1}
              step={k.endsWith("_usd") ? "any" : 1}
              defaultValue={info.overrides[k] ?? ""}
              placeholder="Automatic"
            />
          </Label>
        ))}
        {!info.subscription && (
          <RateEditor initial={info.overrides.rates ?? []} />
        )}
        <div className="actions wide">
          <Button disabled={ctx.busy} variant="primary">
            Save metadata
          </Button>
        </div>
      </form>
    </Panel>
  );
}
