import { type ReactNode, type Ref } from "react";
import { ArrowLeft, type LucideIcon } from "lucide-react";
import { Button, Icon, Link } from "../atoms";

export function DetailHeader({
  back,
  title,
  heading,
  icon,
  badge,
  children,
  actions,
}: {
  back:
    | { href: string; label: string }
    | { label: string; onClick: () => void; disabled?: boolean };
  heading?: Ref<HTMLHeadingElement>;
  title: string;
  icon?: ReactNode;
  badge?: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
}) {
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

export function DetailSection({
  title,
  icon,
  action,
  children,
}: {
  title: string;
  icon: LucideIcon;
  action?: ReactNode;
  children: ReactNode;
}) {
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

export type DetailItem = [label: string, value: ReactNode];
export function DetailList({
  items,
  metrics = false,
}: {
  items: DetailItem[];
  metrics?: boolean;
}) {
  return (
    <dl className={metrics ? "detail-metrics" : "detail-list"}>
      {items.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
