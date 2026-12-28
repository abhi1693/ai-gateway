import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useSignOut } from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { replacePage } from "@/lib/navigation";
import { withInvitation } from "@/lib/account-scope";
import { notifyError } from "@/ui/feedback";

// Signing out in one tab must not leave private data on screen in another.
const channel =
  typeof window !== "undefined" && "BroadcastChannel" in window
    ? new BroadcastChannel("ai-gateway-session")
    : null;

export function useSessionChanges() {
  useEffect(() => {
    const changed = () => location.replace(withInvitation("/"));
    // A frozen page can miss a sign-out or an OIDC callback in another tab.
    function restore(event: PageTransitionEvent) {
      if (event.persisted) location.reload();
    }
    channel?.addEventListener("message", changed);
    window.addEventListener("pageshow", restore);
    return () => {
      channel?.removeEventListener("message", changed);
      window.removeEventListener("pageshow", restore);
    };
  }, []);
}

export function useEndSession(csrf: string) {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const signOut = useSignOut({
    request: { headers: { "X-CSRF-Token": csrf } },
  });

  async function leave() {
    setBusy(true);
    try {
      await signOut.mutateAsync();
    } catch (e) {
      // An ended or replaced session is already signed out of this tab.
      if (!(e instanceof ApiError && [401, 403].includes(e.status))) {
        notifyError("Couldn’t sign out. Please try again.");
        setBusy(false);
        return;
      }
    }
    await client.cancelQueries();
    client.clear();
    channel?.postMessage("changed");
    replacePage(withInvitation("/"));
  }

  return { busy, leave };
}
