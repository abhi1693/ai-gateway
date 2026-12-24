import { SearchActivity } from "@/components/search-activity";
import { ExecutionCost } from "@/components/costs/execution-cost";
import { Summary as CostSummary } from "@/components/costs/summary";
import { defaultRange } from "@/components/costs/shared";
import { ArrowUpRight } from "lucide-react";
import { Icon, Link } from "@/ui/atoms";
import type { ChatDetail } from "@/lib/api/generated";
import { traceLink } from "@/components/monitoring/links";
import { ms } from "@/components/monitoring/format";
import { record } from "@/components/playground/model";

function cacheResult(cache: ChatDetail["cache"]) {
  if (!cache?.reason) return cache?.status;
  const reason =
    cache.reason === "request"
      ? "fresh answer requested"
      : cache.reason.replaceAll("_", " ");
  return cache.status + " · " + reason;
}

export function Metrics({
  value,
  details = false,
}: Readonly<{
  value: ChatDetail;
  details?: boolean;
}>) {
  const usage = record(value.response?.usage);
  const http = value.http_status ? "HTTP " + value.http_status : "";
  const rows = [
    [
      "Status",
      value.status === "completed" && http
        ? http
        : [value.status, http].filter(Boolean).join(" · "),
    ],
    ["Duration", value.duration_ms !== null ? ms(value.duration_ms) : null],
    [
      "First token",
      value.first_token_ms !== null ? ms(value.first_token_ms) : null,
    ],
    ["Tokens", usage.total_tokens],
    ["Cache", cacheResult(value.cache)],
    ...(details
      ? [
          ["Input", usage.prompt_tokens ?? usage.input_tokens],
          ["Output", usage.completion_tokens ?? usage.output_tokens],
          [
            "Web searches",
            value.response?.web_search_provider
              ? null
              : value.response?.web_search_calls,
          ],
          [
            "Finish reason",
            Array.isArray(value.response?.choices)
              ? value.response.choices[0]?.finish_reason
              : value.response?.status,
          ],
          ["Model", value.response?.model],
          ["Request ID", value.request_id],
        ]
      : []),
  ];
  return (
    <div className={details ? "pg-metrics pg-metrics-detail" : "pg-metrics"}>
      {rows.map(([k, v]) =>
        typeof v === "number" || typeof v === "string" ? (
          <span key={String(k)} data-metric={k}>
            <span>{String(k)}</span>{" "}
            {typeof v === "number" ? v.toLocaleString() : v}
          </span>
        ) : null,
      )}
      <SearchActivity response={value.response} />
      <ExecutionCost title={"Turn " + value.number} trace={value.trace_id} />
      {details && (
        <CostSummary
          inline
          title="Conversation"
          filters={{
            chat_id: value.chat.id,
            period: "custom",
            ...defaultRange(),
          }}
        />
      )}
      {value.trace_id && (
        <Link href={traceLink(value.trace_id)}>
          View trace <Icon icon={ArrowUpRight} />
        </Link>
      )}
    </div>
  );
}
