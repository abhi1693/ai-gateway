import type { ComponentProps } from "react";
import type { LucideIcon } from "lucide-react";
import { classes } from "../atoms/button-styles";
import { Icon } from "../atoms/icon";
import { Link } from "../atoms/link";

export function IconLink({
  icon,
  label,
  className,
  variant = "secondary",
  ...props
}: Omit<ComponentProps<typeof Link>, "children"> & {
  href: string;
  icon: LucideIcon;
  label: string;
}) {
  return (
    <Link
      {...props}
      variant={variant}
      className={classes("square", className)}
      aria-label={label}
      title={label}
    >
      <Icon icon={icon} />
    </Link>
  );
}
