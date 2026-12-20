import { useState } from "react";
import { Button, Input, Label, Select } from "@/ui/atoms";
import {
  useSaveModelMetadata,
  type Insight,
  type Quota,
  type Overrides,
} from "@/lib/api/generated";
import { Panel, type Context } from "./workspace";
import { Facts } from "./resources";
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
  if (
    !info ||
    (info.values.input_usd == null && info.values.output_usd == null)
  )
    return "—";
  return usd(info.values.input_usd) + " / " + usd(info.values.output_usd);
}
const date = (at: number) => new Date(at * 1000).toLocaleString();
const fields = {
  context: "Context tokens",
  input: "Max input tokens",
  output: "Max output tokens",
  input_usd: "Input / 1M",
  output_usd: "Output / 1M",
  cache_read_usd: "Cache read / 1M",
  cache_write_usd: "Cache write / 1M",
  structured_outputs: "Structured output",
  web_search: "Web search",
  reasoning: "Reasoning",
  streaming: "Streaming",
  intelligence_index: "Intelligence index",
  coding_agent_index: "Coding agent index",
  decision_index: "Decision index",
};
export function ModelInsights({
  info,
  quota,
}: {
  info: Insight;
  quota?: Quota | null;
}) {
  const [period, setPeriod] = useState("24h");
  const stats = info.windows[period];
  return (
    <>
      <h3>Model specifications</h3>
      <Facts
        items={Object.entries(fields)
          .filter(
            ([key]) =>
              info.values[key] != null || ["context", "output"].includes(key),
          )
          .map(([key, label]) => [
            label,
            <span key={key}>
              {key.endsWith("_usd")
                ? usd(info.values[key])
                : display(info.values[key])}{" "}
              {info.sources[key] && <small>{info.sources[key]}</small>}
            </span>,
          ])}
      />
      <Facts
        items={["input", "output"].flatMap((kind): [string, string][] => {
          const modes = Object.keys(info.values).filter(
            (k) => k.startsWith(kind + "_") && info.values[k] === true,
          );
          return modes.length
            ? [
                [
                  kind === "input" ? "Input formats" : "Output formats",
                  modes.map((k) => k.slice(kind.length + 1)).join(", ") +
                    " · " +
                    info.sources[modes[0]],
                ],
              ]
            : [];
        })}
      />
      {info.image_profile && (
        <Facts
          items={[
            [
              "Image capabilities",
              imageSummary(info.image_profile) +
                (info.stale.includes("Provider") ? " · stale" : ""),
            ],
            [
              "Size or aspect ratio",
              info.image_profile.image_aspect_ratios?.join(", ") ||
                info.image_profile.image_sizes
                  .map((s) => s.replace("x", " × "))
                  .join(", ") ||
                "Model default",
            ],
            [
              "Image quality",
              info.image_profile.image_qualities.join(", ") || "Model default",
            ],
            [
              "Input images",
              (info.image_profile.image_max_inputs ?? 0) > 0
                ? (info.image_profile.image_min_inputs ?? 0) +
                  "–" +
                  info.image_profile.image_max_inputs +
                  " including the source"
                : "Text only",
            ],
          ]}
        />
      )}
      {info.reasoning_efforts && (
        <Facts
          items={[
            [
              "Reasoning levels",
              (info.reasoning_efforts.join(", ") || "No explicit levels") +
                (info.stale.includes("Provider") ? " · stale" : ""),
            ],
          ]}
        />
      )}
      {info.subscription && (
        <p>Subscription usage counts against the account quota.</p>
      )}
      {quota && (
        <>
          <h3>Provider account quota</h3>
          <small>
            Checked {date(quota.checked_at)}{" "}
            {quota.model && " · " + quota.model}
          </small>
          <Facts
            items={quota.windows.map((w, i) => [
              w.label + " · " + (w.minutes ? w.minutes + " min" : i + 1),
              (w.used_percent != null
                ? display(100 - w.used_percent, "%")
                : display(w.remaining)) +
                " remaining" +
                (w.resets_at ? " · resets " + date(w.resets_at) : ""),
            ])}
          />
        </>
      )}
      <div className="record-head">
        <h3>Workspace performance</h3>
        <Select
          aria-label="Measurement window"
          value={period}
          onChange={(e) => setPeriod(e.target.value)}
        >
          {["5m", "1h", "24h", "7d", "30d"].map((p) => (
            <option key={p}>{p}</option>
          ))}
        </Select>
      </div>
      {stats ? (
        <>
          <Facts
            items={[
              ["Requests", display(stats.requests)],
              ["Successful", display(stats.success_pct, "%")],
              ["Mean duration", display(stats.duration_ms, " ms")],
              ["Mean time to first token", display(stats.first_ms, " ms")],
              ["Mean time before dispatch", display(stats.dispatch_ms, " ms")],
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
              ["Estimated cost", usd(stats.estimate_usd)],
            ]}
          />
          <small>
            Throughput includes request overhead. Estimates use current base
            prices and require complete token counts. Discounts, cache rates and
            extra fees may change the bill.
          </small>
        </>
      ) : (
        <p>No requests recorded in this window.</p>
      )}
      {Object.keys(info.endpoints).length > 0 && (
        <details>
          <summary>
            OpenRouter endpoint comparisons ·{" "}
            {Object.keys(info.endpoints).length}
          </summary>
          <p>
            External observations over 30 minutes. These rates apply through
            OpenRouter.
          </p>
          {Object.entries(info.endpoints).map(([name, v]) => (
            <section key={name}>
              <h4>{name}</h4>
              <Facts
                items={[
                  [
                    "Input / output per 1M",
                    usd(v.input_usd) + " / " + usd(v.output_usd),
                  ],
                  ["Uptime", display(v.uptime_30m, "%")],
                  ["Median latency", display(v.latency_p50, " s")],
                  ["Median throughput", display(v.throughput_p50, " tokens/s")],
                ]}
              />
            </section>
          ))}
        </details>
      )}
      <h3>Last updated</h3>
      <Facts
        items={Object.entries(info.times).map(([label, at]) => [
          label,
          date(at) + (info.stale.includes(label) ? " · Stale" : ""),
        ])}
      />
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
  const keys: (keyof Overrides)[] = info.subscription
    ? ["context", "output"]
    : ["context", "output", "input_usd", "output_usd"];
  return (
    <Panel title="Metadata overrides">
      <p>
        Enter limits in tokens and prices in USD per million tokens. Leave a
        field empty to use the source value. These settings only affect this
        provider account’s estimates and displayed limits.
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
        <div className="actions wide">
          <Button disabled={ctx.busy} variant="primary">
            Save metadata
          </Button>
        </div>
      </form>
    </Panel>
  );
}
