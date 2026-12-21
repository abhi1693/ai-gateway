"use client";

import type { ComponentProps } from "react";
import { Search } from "lucide-react";
import { Icon, Input, Label } from "@/ui/atoms";

export function SearchField({
  label,
  ...props
}: ComponentProps<typeof Input> & { label: string }) {
  return (
    <Label className="lookup">
      <Icon icon={Search} />
      <Input type="search" aria-label={label} placeholder={label} {...props} />
    </Label>
  );
}
