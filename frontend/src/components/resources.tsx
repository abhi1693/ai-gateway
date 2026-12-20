"use client";

import { Link } from "@/ui/atoms";
import { localPage } from "@/lib/navigation";
import { Pencil } from "lucide-react";
import type { ReactNode } from "react";
export { Table, type Column } from "@/ui/organisms/table";
export { Confirm } from "@/ui/organisms/confirm";
export type View = "list" | "add" | "detail" | "edit";
export function recordId() {
  const parts = localPage().split("/");
  return parts[1] === "providers" ? parts[3] : parts[2];
}
export function Missing({ href }: { href: string }) {
  return (
    <div className="panel">
      <h2>Record unavailable</h2>
      <p>This record may have been removed or renamed.</p>
      <Link href={href}>Back to list</Link>
    </div>
  );
}
export function Edit({
  href,
  name,
  compact = false,
}: {
  href: string;
  name: string;
  compact?: boolean;
}) {
  return (
    <Link
      href={href + "/edit"}
      className={compact ? "button square" : "button"}
      aria-label={"Edit " + name}
      title={"Edit " + name}
    >
      <Pencil />
      {!compact && "Edit"}
    </Link>
  );
}
export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="facts">
      {items.map(([label, v]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}
