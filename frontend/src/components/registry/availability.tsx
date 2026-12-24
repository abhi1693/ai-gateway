"use client";

import { Link, Badge } from "@/ui/atoms";
import type { AccountModel, WorkspaceInfo } from "@/lib/api/generated";
import { groupHref } from "@/components/providers/directory";
import { OpenPlayground } from "@/components/playground/open-playground";
import { modelKey } from "@/components/model-link";
import { operations, shortDate, type Offer } from "./format";

export function Availability({
  workspace,
  offer,
  listed,
}: Readonly<{
  workspace: WorkspaceInfo;
  offer: Offer;
  listed: AccountModel[];
}>) {
  if (
    !listed.length &&
    !workspace.provider_catalog.some((p) => p.id === offer.provider)
  )
    return <p className="catalog-muted">This provider is disabled.</p>;
  if (!listed.length)
    return (
      <p className="catalog-muted">
        No matching model in this workspace.{" "}
        <Link href={groupHref(offer.provider)}>Manage accounts</Link> or{" "}
        <Link href="/models?view=workspace">check workspace models</Link>.
      </p>
    );
  return (
    <div className="catalog-listed">
      {listed.map((item) => (
        <div key={item.name + ":" + item.model}>
          <Link href={"/models/" + modelKey(item.name, item.model)}>
            {item.name}
          </Link>
          <Badge muted={!item.enabled}>
            {item.enabled ? "Enabled" : "Disabled"}
          </Badge>
          {item.enabled && (
            <span>
              {item.operations.map((op) => operations[op]).join(" · ")}
            </span>
          )}
          <small>Checked {shortDate(item.checked)}</small>
          {item.enabled && offer.facts.operation !== "decision" && (
            <OpenPlayground
              target={item.name + "/" + item.model}
              image={offer.facts.operation === "image"}
            />
          )}
        </div>
      ))}
    </div>
  );
}
