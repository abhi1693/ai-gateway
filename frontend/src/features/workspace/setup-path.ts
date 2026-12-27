import { localPage, workspaceId } from "@/lib/navigation";

export const setupPath = "/setup";
export function inSetup() {
  return localPage() === setupPath;
}
export function connectionDestination(normal: string) {
  return inSetup() ? "/overview" : normal;
}

// External OAuth returns to the standard provider callback in this tab.
export function setupAuthorization(start: boolean) {
  const key = "setup-oauth:" + workspaceId();
  try {
    if (start) {
      if (inSetup()) sessionStorage.setItem(key, String(Date.now()));
      else sessionStorage.removeItem(key);
      return false;
    }
    const started = Number(sessionStorage.getItem(key));
    sessionStorage.removeItem(key);
    return Date.now() - started < 15 * 60_000;
  } catch {
    return false;
  }
}
