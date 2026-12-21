import type { ComponentProps } from "react";
import type { LucideIcon } from "lucide-react";
import { classes } from "./button-styles";
import { Button } from "./button";
import { Icon } from "./icon";

export function IconButton({
  label,
  icon,
  ...props
}: Omit<ComponentProps<typeof Button>, "children"> & {
  label: string;
  icon: LucideIcon;
}) {
  return (
    <Button
      {...props}
      className={classes("square", props.className)}
      title={label}
      aria-label={label}
    >
      <Icon icon={icon} />
    </Button>
  );
}
