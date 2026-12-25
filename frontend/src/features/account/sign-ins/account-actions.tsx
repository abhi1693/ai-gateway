import { UserPlus } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import type { useBrowserActions } from "./browser-session";

export function AccountActions({
  actions,
  primary = false,
  single = false,
}: Readonly<{
  actions: ReturnType<typeof useBrowserActions>;
  primary?: boolean;
  single?: boolean;
}>) {
  return (
    <>
      <Button
        variant={primary ? "primary" : "secondary"}
        disabled={actions.busy}
        onClick={() => void actions.add()}
      >
        <Icon icon={UserPlus} />
        Add account
      </Button>
      <Button
        variant="quiet"
        disabled={actions.busy}
        onClick={() => void actions.logout()}
      >
        {single ? "Sign out" : "Sign out of all accounts"}
      </Button>
    </>
  );
}
