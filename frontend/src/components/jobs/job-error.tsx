import { ApiError } from "@/lib/api/request";
import { Link } from "@/ui/atoms";
import { problem } from "@/components/inference";

export function JobError({ error }: { error: unknown }) {
  return (
    <p role="alert">
      {error instanceof ApiError && error.status === 401 ? (
        <Link href="/">Session expired. Sign in again</Link>
      ) : (
        problem(error)
      )}
    </p>
  );
}
