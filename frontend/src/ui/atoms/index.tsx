import type { ComponentProps, ReactNode } from "react";
import { scopedHref } from "@/lib/navigation";
import { type LucideIcon } from "lucide-react";
type Variant = "primary" | "secondary" | "quiet" | "danger" | "destructive";
const classes = (...items: (string | undefined | false)[]) =>
  items.filter(Boolean).join(" ");
export function Button({
  variant = "secondary",
  className,
  ...props
}: ComponentProps<"button"> & { variant?: Variant }) {
  return (
    <button {...props} className={classes("ui-button", variant, className)} />
  );
}
export function Icon({ icon: Glyph }: { icon: LucideIcon }) {
  return <Glyph aria-hidden strokeWidth={1.8} />;
}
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
      type="button"
      {...props}
      className={classes("square", props.className)}
      title={label}
      aria-label={label}
    >
      <Icon icon={icon} />
    </Button>
  );
}
export function Link({
  variant,
  className,
  ...props
}: ComponentProps<"a"> & { variant?: Variant }) {
  return (
    <a
      {...props}
      href={props.href && scopedHref(props.href)}
      className={classes(variant && "button", variant, className)}
    />
  );
}
export function Image(props: ComponentProps<"img"> & { alt: string }) {
  return <img decoding="async" {...props} />;
}
export function AudioPlayer(props: ComponentProps<"audio">) {
  return <audio controls preload="metadata" {...props} />;
}
export function VideoPlayer(props: ComponentProps<"video">) {
  return <video controls playsInline preload="metadata" {...props} />;
}
export function Label(props: ComponentProps<"label">) {
  return <label {...props} />;
}
export function Input(props: ComponentProps<"input">) {
  return <input {...props} />;
}
export function Textarea(props: ComponentProps<"textarea">) {
  return <textarea {...props} />;
}
export { Select, Combobox } from "./combobox";
export function Badge({
  children,
  muted,
}: {
  children: ReactNode;
  muted?: boolean;
}) {
  return <span className={muted ? "pill off" : "pill"}>{children}</span>;
}
export function Progress({
  label,
  value,
  valueText,
  tone,
}: {
  label: string;
  value: number;
  valueText?: string;
  tone?: "normal" | "warning" | "high" | "limit";
}) {
  return (
    <progress
      aria-label={label}
      max={100}
      value={Math.max(0, Math.min(100, value))}
      className="ui-progress"
      aria-valuetext={valueText}
      data-tone={tone ?? (value <= 10 ? "warning" : "normal")}
    />
  );
}
