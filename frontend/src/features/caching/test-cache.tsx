import { ErrorToast } from "@/ui/organisms/notifications";
import { CircleCheck, Plug } from "lucide-react";
import { useTestCache, type Connection } from "@/lib/api/generated";
import { Button } from "@/ui/atoms";

export function TestCache({
  draft,
  options,
  disabled,
}: Readonly<{
  draft: Connection;
  options: RequestInit;
  disabled: boolean;
}>) {
  const test = useTestCache({ request: options });
  const renderTestResult = () => {
    if (test.isError || test.data?.ok === false)
      return (
        <ErrorToast message="The cache test failed. Check the storage limits and try again." />
      );
    return test.data?.ok ? (
      <output className="status-small">
        <CircleCheck />
        Test passed · Write, read and delete in {test.data.duration_ms ||
          "<1"}{" "}
        ms
      </output>
    ) : null;
  };
  return (
    <div className="cache-test">
      <Button
        disabled={disabled || test.isPending}
        onClick={() => test.mutate({ data: draft })}
      >
        <Plug />
        {test.isPending ? "Testing…" : "Test cache"}
      </Button>
      {renderTestResult()}
    </div>
  );
}
