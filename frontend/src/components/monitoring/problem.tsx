import { ErrorToast } from "@/ui/organisms/notifications";
import { Link } from "@/ui/atoms";
import type { ReactNode } from "react";
import { ApiError } from "@/lib/api/request";

export function Problem({
  error,
  children,
}: Readonly<{
  error: unknown;
  children?: ReactNode;
}>) {
  if (!error) return null;
  const status = error instanceof ApiError ? error.status : 0;
  if (![401, 404, 400, 422].includes(status)) {
    return (
      <>
        <ErrorToast message="Could not refresh monitoring. Displayed results may be out of date." />
        {children}
      </>
    );
  }
  const renderRecovery = () => {
    if (status === 401)
      return <Link href="/">Session expired. Sign in again</Link>;
    return status === 404
      ? "This trace is unavailable in your workspace or outside the 30-day history."
      : "The filters or page have expired. Open the latest requests.";
  };
  return (
    <div role="alert" className="monitor-alert">
      {renderRecovery()} {children}
    </div>
  );
}
