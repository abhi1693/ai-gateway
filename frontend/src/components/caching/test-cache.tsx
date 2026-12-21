import { CircleCheck, Plug } from "lucide-react";
import { useTestCache, type Connection } from "@/lib/api/generated";
import { Button } from "@/ui/atoms";

export function TestCache({
  draft,
  options,
  disabled,
}: {
  draft: Connection;
  options: RequestInit;
  disabled: boolean;
}) {
  const test = useTestCache({ request: options });
  return (
    <div className="cache-test">
      <Button
        disabled={disabled || test.isPending}
        onClick={() => test.mutate({ data: draft })}
      >
        <Plug />
        {test.isPending ? "Testing…" : "Test cache"}
      </Button>
      {test.isError || test.data?.ok === false ? (
        <small role="alert">
          The cache test failed. Check the storage limits and try again.
        </small>
      ) : (
        <small role="status">
          {test.data?.ok ? (
            <>
              <CircleCheck />
              Test passed · Write, read and delete in{" "}
              {test.data.duration_ms || "<1"} ms
            </>
          ) : (
            "Uses a temporary entry. No model call."
          )}
        </small>
      )}
    </div>
  );
}
