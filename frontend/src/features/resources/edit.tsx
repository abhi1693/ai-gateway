"use client";

import { Icon, Link } from "@/ui/atoms";
import { IconLink } from "@/ui/molecules";
import { Pencil } from "lucide-react";

export function Edit({
  href,
  name,
  compact = false,
}: Readonly<{
  href: string;
  name: string;
  compact?: boolean;
}>) {
  const label = "Edit " + name;
  const target = href + "/edit";
  if (compact) return <IconLink href={target} icon={Pencil} label={label} />;
  return (
    <Link href={target} variant="secondary" aria-label={label} title={label}>
      <Icon icon={Pencil} />
      Edit
    </Link>
  );
}
