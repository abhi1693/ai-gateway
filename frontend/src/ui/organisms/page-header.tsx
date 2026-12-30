"use client";

import type { ReactNode } from "react";
import { ArrowLeft } from "lucide-react";
import { Icon, Link } from "@/ui/atoms";
import type { Destination } from "./sidebar";

export function PageHeader({
  title,
  icon,
  parent,
  action,
}: Readonly<{
  title: string;
  icon?: ReactNode;
  parent?: Destination | readonly [name: string, url: string];
  action?: ReactNode;
}>) {
  return (
    <>
      {parent && (
        <Link className="back-link" href={parent[1]}>
          <Icon icon={ArrowLeft} />
          {parent[0]}
        </Link>
      )}
      <header className="page-header">
        <h1>
          {icon}
          {title}
        </h1>
        {action}
      </header>
    </>
  );
}
