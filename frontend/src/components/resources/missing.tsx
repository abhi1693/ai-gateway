"use client";

import { Link } from "@/ui/atoms";

export function Missing({ href }: Readonly<{ href: string }>) {
  return (
    <div className="panel">
      <h2>Record unavailable</h2>
      <p>This record may have been removed or renamed.</p>
      <Link href={href}>Back to list</Link>
    </div>
  );
}
