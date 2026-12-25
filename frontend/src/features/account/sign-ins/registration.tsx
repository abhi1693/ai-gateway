"use client";

import { Button } from "@/ui/atoms";
import { useBrowserActions } from "./browser-session";

export function Registration({
  actions,
}: Readonly<{
  actions: ReturnType<typeof useBrowserActions>;
}>) {
  return (
    <div className="account-registration">
      <p>This sign-in isn’t registered.</p>
      <Button
        variant="primary"
        disabled={actions.busy}
        onClick={() => void actions.add(true)}
      >
        Create account
      </Button>
    </div>
  );
}
