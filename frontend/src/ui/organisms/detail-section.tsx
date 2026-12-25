import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { Icon } from "@/ui/atoms";

export function DetailSection({
  title,
  icon,
  action,
  children,
}: Readonly<{
  title: string;
  icon: LucideIcon;
  action?: ReactNode;
  children: ReactNode;
}>) {
  return (
    <section className="detail-section" aria-label={title}>
      <div className="detail-heading">
        <h2>
          <Icon icon={icon} />
          {title}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}
