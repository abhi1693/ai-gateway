"use client";

import { Plus } from "lucide-react";
import { Link } from "@/ui/atoms";
import { connectHref, type Group } from "./directory";

export function ProviderActions({ group }: Readonly<{ group: Group }>) {
  const { choice, id } = group;
  if (!choice?.methods.length) return null;
  return (
    <Link variant="primary" href={connectHref(id)}>
      <Plus />
      Add account
    </Link>
  );
}
