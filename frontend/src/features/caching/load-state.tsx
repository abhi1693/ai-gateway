import { Button } from "@/ui/atoms";

export function LoadState({
  query,
}: {
  query: { isError: boolean; refetch: () => Promise<unknown> };
}) {
  return query.isError ? (
    <div role="alert">
      Could not load cache settings.{" "}
      <Button onClick={() => void query.refetch()}>Try again</Button>
    </div>
  ) : (
    <output className="status-block">Loading cache settings…</output>
  );
}
