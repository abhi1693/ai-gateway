"use client";

import { Disclosure } from "@/ui/molecules/disclosure";
import { Link } from "@/ui/atoms";
import type { Call } from "@/lib/api/generated";
import type { Context, AccountContext } from "@/components/workspace/context";
import { getConnections, href } from "@/components/providers/connections";
import { modelKey } from "@/components/model-link";
import { label, ms, number, usd } from "./format";
import { DetailList } from "@/ui/templates/detail";

export function CallDetail({
  item: c,
  index,
  ctx,
}: Readonly<{
  item: Call;
  index: number;
  ctx: Context | AccountContext;
}>) {
  const connection = ("owner" in ctx.data ? getConnections(ctx.data) : []).find(
    (x) => x.name === c.connection,
  );
  let check;
  if (c.validation) check = label(c.validation);
  else if (c.schema_valid == null) check = "Unchecked";
  else if (c.schema_valid) check = "Valid";
  else check = "Invalid";
  return (
    <li>
      <div className="monitor-call">
        <strong>
          {index + 1}. {c.fallback ? "Fallback" : label(c.role)}
          {c.session_affinity && <small>Session affinity</small>}
        </strong>
        <div>
          {connection ? (
            <Link href={"/models/" + modelKey(connection.name, c.model)}>
              {c.model}
            </Link>
          ) : (
            c.model
          )}
          <small>
            {connection ? (
              <Link href={href(connection)}>{c.connection}</Link>
            ) : (
              (c.connection ?? "Unknown provider account")
            )}
            {c.effort && " · " + c.effort}
            {c.model_id && (
              <>
                {" "}
                ·{" "}
                <Link
                  href={
                    ("owner" in ctx.data
                      ? "/models/catalog/"
                      : "/account/models/") + c.model_id
                  }
                >
                  Model specifications
                </Link>
              </>
            )}
            {c.provider_id && (
              <>
                {" "}
                ·{" "}
                <Link
                  href={
                    ("owner" in ctx.data
                      ? "/providers/"
                      : "/account/providers/") + c.provider_id
                  }
                >
                  Provider
                </Link>
              </>
            )}
          </small>
        </div>
        <div>
          {!c.dispatched
            ? "Skipped"
            : c.success == null
              ? "Unknown"
              : c.success
                ? "Succeeded"
                : "Failed"}
          {c.generated_images != null && c.generated_images > 0 && (
            <small>
              {number(c.generated_images)}{" "}
              {c.generated_images === 1 ? "image" : "images"} generated
            </small>
          )}
          {c.failure && <small>{label(c.failure)}</small>}
          {c.slow && <small>Slow call</small>}
          {c.circuit && (
            <small>
              Circuit {label(c.circuit).toLowerCase()}
              {c.cooldown_seconds ? " · " + c.cooldown_seconds + " s" : ""}
            </small>
          )}
          {c.provider_status != null && (
            <small>Provider HTTP {c.provider_status}</small>
          )}
          {c.status != null && c.status !== c.provider_status && (
            <small>Gateway status {c.status}</small>
          )}
        </div>
        <div>
          {c.role === "answer" ? check : "—"}
          <small>Validation</small>
        </div>
        <div>
          {ms(c.duration_ms)}
          <small>First token {ms(c.first_token_ms)}</small>
        </div>
        <div>
          {number(c.tokens)} tokens
          {c.estimated_usd != null && (
            <small>{usd(c.estimated_usd)} known spend</small>
          )}
        </div>
      </div>
      <Disclosure summary="Call details">
        <div className="monitor-groups">
          <DetailList
            className="monitor-values"
            fallback="Unknown"
            items={[
              ["Target", c.target],
              ["Alias path", c.alias_path?.join(" → ") || null],
              ["Reported model", c.reported_model],
              ["Web operations", number(c.web_operations)],
              ["Completed searches", number(c.searches)],
            ]}
          />
          <DetailList
            className="monitor-values"
            fallback="Unknown"
            items={[
              ["Input tokens", number(c.input_tokens)],
              ["Output tokens", number(c.output_tokens)],
              ["Cached input", number(c.cached_tokens)],
              ["Reasoning", number(c.reasoning_tokens)],
            ]}
          />
        </div>
      </Disclosure>
    </li>
  );
}
