import { ErrorToast } from "@/ui/organisms/notifications";
import { ApiError } from "@/lib/api/request";
import { Link } from "@/ui/atoms";
import { problem } from "@/features/playground/inference";

export function JobError({ error }: Readonly<{ error: unknown }>) {
  if (!(error instanceof ApiError) || error.status >= 500)
    return <ErrorToast message={problem(error)} />;
  return (
    <p role="alert">
      {error.status === 401 ? (
        <Link href="/">Session expired. Sign in again</Link>
      ) : (
        problem(error)
      )}
    </p>
  );
}
