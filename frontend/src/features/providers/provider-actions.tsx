"use client";

import { Plus } from "lucide-react";
import { Link } from "@/ui/atoms";
import { base, type Group } from "./directory";

export function ProviderActions({ group }: Readonly<{ group: Group }>) {
  const { choice, id } = group;
  if (!choice?.methods.length) return null;
  return (
    <Link
      variant="primary"
      href={base + "/add?provider=" + encodeURIComponent(id)}
    >
      <Plus />
      Add account
    </Link>
  );
}
