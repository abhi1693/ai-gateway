export type Variant =
  "primary" | "secondary" | "quiet" | "danger" | "destructive";

export const classes = (...items: (string | undefined | false)[]) =>
  items.filter(Boolean).join(" ");
