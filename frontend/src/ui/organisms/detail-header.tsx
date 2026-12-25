import type { ReactNode, Ref } from "react";
import { ArrowLeft } from "lucide-react";
import { Button, Icon, Link } from "@/ui/atoms";

export function DetailHeader({
  back,
  title,
  heading,
  icon,
  badge,
  children,
  actions,
}: Readonly<{
  back:
    | { href: string; label: string }
    | { label: string; onClick: () => void; disabled?: boolean };
  heading?: Ref<HTMLHeadingElement>;
  title: string;
  icon?: ReactNode;
  badge?: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
}>) {
  return (
    <>
      {"href" in back ? (
        <Link className="back-link" href={back.href}>
          <Icon icon={ArrowLeft} />
          {back.label}
        </Link>
      ) : (
        <Button
          type="button"
          variant="quiet"
          className="back-link"
          onClick={back.onClick}
          disabled={back.disabled}
        >
          <Icon icon={ArrowLeft} />
          {back.label}
        </Button>
      )}
      <header className="page-header detail-header">
        <div className="detail-identity">
          {icon}
          <div>
            <div className="detail-name">
              <h1 ref={heading} tabIndex={heading ? -1 : undefined}>
                {title}
              </h1>
              {badge}
            </div>
            {children && <div className="detail-meta">{children}</div>}
          </div>
        </div>
        {actions && <div className="detail-actions">{actions}</div>}
      </header>
    </>
  );
}
