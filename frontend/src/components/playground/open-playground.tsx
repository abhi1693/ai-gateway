import { MessagesSquare } from "lucide-react";
import { Icon, Link } from "@/ui/atoms";

export function OpenPlayground({
  target,
  account,
  image,
  children = "Open Playground",
  variant = "secondary",
}: {
  children?: string;
  variant?: "primary" | "secondary";
} & (
  | { target: string; account?: never; image?: boolean }
  | { target?: never; account: string; image?: never }
)) {
  const params = new URLSearchParams(
    account !== undefined
      ? { sourceAccount: account }
      : { [image ? "imageTarget" : "target"]: target },
  );
  return (
    <Link variant={variant} href={"/playground?" + params}>
      <Icon icon={MessagesSquare} />
      {children}
    </Link>
  );
}
