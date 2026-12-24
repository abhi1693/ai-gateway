import type { ComponentProps, ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { Icon, Link } from "../atoms";
import { SearchField } from "./search-field";

export function TableTools({
  search,
  children,
  action,
  className,
}: Readonly<{
  search: ComponentProps<typeof SearchField>;
  children?: ReactNode;
  action?: { href: string; icon: LucideIcon; label: string };
  className?: string;
}>) {
  return (
    <div className={className ? "list-tools " + className : "list-tools"}>
      <SearchField {...search} />
      {children}
      {action && (
        <Link variant="primary" className="add-record" href={action.href}>
          <Icon icon={action.icon} />
          {action.label}
        </Link>
      )}
    </div>
  );
}
