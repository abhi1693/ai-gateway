import { Link } from "@/ui/atoms";
import type { ReactNode } from "react";
import { ApiError } from "@/lib/api/request";

export function Problem({
  error,
  children,
}: {
  error: unknown;
  children?: ReactNode;
}) {
  if (!error) return null;
  const status = error instanceof ApiError ? error.status : 0;
  return (
    <div role="alert" className="monitor-alert">
      {status === 401 ? (
        <Link href="/">Session expired. Sign in again</Link>
      ) : status === 404 ? (
        "This trace is unavailable in your workspace or outside the 30-day history."
      ) : status === 400 || status === 422 ? (
        "The filters or page have expired. Open the latest requests."
      ) : (
        "Could not refresh monitoring. Displayed results may be out of date."
      )}{" "}
      {children}
    </div>
  );
}
