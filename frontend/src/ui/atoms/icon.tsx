import type { LucideIcon } from "lucide-react";

export function Icon({ icon: Glyph }: { icon: LucideIcon }) {
  return <Glyph aria-hidden strokeWidth={1.8} />;
}
