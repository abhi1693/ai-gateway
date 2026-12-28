import { ChevronRight, Network, Route, ShieldCheck } from "lucide-react";
import type {
  Alias,
  WorkspaceCaching,
  WorkspaceInfo,
} from "@/lib/api/generated";
import { Badge, Link } from "@/ui/atoms";
import { DetailList, DetailSection } from "@/ui/organisms/detail";
import { connectionName, describe, duration, modes, summarize } from "./policy";

export function AliasPreview({
  alias,
  config,
  graph,
}: Readonly<{
  alias: Alias;
  config: WorkspaceCaching;
  graph: WorkspaceInfo["aliases"];
}>) {
  const {
    policy: value,
    nested,
    varies,
    promptVaries,
    writeVaries,
    kept,
    entry,
  } = summarize(alias, graph, config);
  const restricted = alias.evaluator || alias.decision || entry.search;
  let reply;
  if (varies)
    reply =
      "The selected target determines whether it can reuse the first answer.";
  else if (!value.response) reply = "Starts another provider call.";
  else if (kept)
    reply = "Reuses the completed answer for " + duration(value.ttl) + ".";
  else
    reply =
      "Joins if the first request is still running. Otherwise it starts a new call.";
  function paidWrites() {
    if (writeVaries) return "Varies by target";
    return value.writes ? "When supported" : "Off";
  }
  function promptReuse() {
    if (promptVaries) return "Varies by target";
    return value.prompt ? "On" : "Off";
  }
  function lifetime() {
    if (!kept) return "—";
    if (varies) return "Depends on target";
    const ttl = duration(value.ttl);
    if (entry.ttl !== value.ttl) return ttl + " · Nested rule";
    return (
      ttl + (alias.cache?.response?.ttl_seconds ? " · Alias" : " · Inherited")
    );
  }
  function concurrentMatches() {
    if (varies) return "Depends on target";
    return value.response ? "One generation" : "Separate calls";
  }
  function responseMode() {
    if (varies) return "Varies by target";
    return value.response ? modes[value.mode] : "Off";
  }
  function responseBadge() {
    if (varies) return "Mixed";
    return value.response ? "On" : "Off";
  }
  return (
    <div className="detail-stack" aria-live="polite">
      <DetailSection
        title="Effective settings"
        icon={ShieldCheck}
        action={
          <Badge muted={!varies && !value.response}>{responseBadge()}</Badge>
        }
      >
        <DetailList
          items={[
            ["Response caching", responseMode()],
            ["Concurrent matches", concurrentMatches()],
            [
              "Storage",
              kept
                ? connectionName(config, value.connection)
                : "No stored answers",
            ],
            ["Lifetime", lifetime()],
            ["Provider prompt reuse", promptReuse()],
            ["Paid writes", paidWrites()],
          ]}
        />
        {alias.published === false && (
          <p className="detail-note">
            This alias is internal. When nested, it can only restrict the entry
            alias.
          </p>
        )}
        {restricted && (
          <p className="detail-note">
            {entry.search
              ? "Live search skips response reuse and provider prompt hints."
              : "Requests using a classifier or evaluator skip response reuse."}
          </p>
        )}
        <div className="detail-foot">
          <Link href="/caching/defaults/edit">
            Workspace defaults <ChevronRight />
          </Link>
        </div>
      </DetailSection>
      {nested.length > 0 && (
        <DetailSection title="Target restrictions" icon={Route}>
          <DetailList items={nested.map((p) => [p.path, describe(p.policy)])} />
        </DetailSection>
      )}
      <DetailSection title="Two identical requests" icon={Network}>
        <ol className="cache-example">
          <li>
            <strong>First request</strong>
            <small>Calls the provider.</small>
          </li>
          <li>
            <strong>Next request</strong>
            <small>{reply}</small>
          </li>
        </ol>
        <p className="detail-note">
          For eligible requests using the same API token and session. Another
          token starts with its own cache.
        </p>
      </DetailSection>
    </div>
  );
}
