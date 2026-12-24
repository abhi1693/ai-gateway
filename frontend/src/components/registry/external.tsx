"use client";

import { ArrowUpRight } from "lucide-react";
import { Link } from "@/ui/atoms";

export function External({
  href,
  children,
}: Readonly<{
  href: string;
  children: React.ReactNode;
}>) {
  return (
    <Link
      target="_blank"
      rel="noopener noreferrer"
      className="catalog-external"
      href={href}
    >
      {children}
      <ArrowUpRight aria-hidden />
    </Link>
  );
}
