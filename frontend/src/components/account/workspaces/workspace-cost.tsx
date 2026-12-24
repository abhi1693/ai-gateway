"use client";

import { workspaceHref } from "@/lib/navigation";
import { Link } from "@/ui/atoms";
import { hasSpend, usd, costLink } from "@/components/costs/shared";
import type { DirectoryRow } from "./editor";

export function WorkspaceCost({ row }: Readonly<{ row: DirectoryRow }>) {
  const usage = row.usage;
  const renderSpend = () => {
    if (usage && hasSpend(usage))
      return (
        <Link
          href={workspaceHref(row.id, costLink({}, "summary", true))}
          aria-label={row.name + " costs this month"}
        >
          {usd(usage.known)}
        </Link>
      );
    return usage?.calls ? "—" : "No calls";
  };
  return (
    <>
      {renderSpend()}
      {!!Number(usage?.reserved) && (
        <small>{usd(usage?.reserved)} reserved</small>
      )}
      {row.remaining && <small>{usd(row.remaining)} remaining</small>}
    </>
  );
}
