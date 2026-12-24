import { Activity } from "lucide-react";
import type { Health } from "@/lib/api/generated";
import { DetailSection } from "@/ui/templates/detail";
import { Table } from "@/ui/organisms/table";
import { date, label } from "@/components/monitoring/format";

export function CircuitStatus({ rows }: Readonly<{ rows?: Health[] }>) {
  if (!rows?.length) return null;
  return (
    <DetailSection title="Connection health" icon={Activity}>
      <Table
        label="circuit breakers"
        empty="No circuit changes."
        rows={rows}
        columns={[
          { label: "Model", value: (r) => r.model ?? "All models" },
          {
            label: "Circuit",
            render: (r) =>
              r.state === "half_open" ? "Testing recovery" : label(r.state),
          },
          {
            label: "Last issue",
            render: (r) => (
              <>
                {r.reason === "authentication"
                  ? "Check credentials"
                  : r.reason === "forbidden"
                    ? "Check access"
                    : label(r.reason)}
                {r.failures > 0 && (
                  <small>
                    {r.failures} {r.failures === 1 ? "failure" : "failures"}
                  </small>
                )}
              </>
            ),
          },
          {
            label: "Next probe",
            render: (r) =>
              r.state === "half_open"
                ? "Next request"
                : r.retry_at
                  ? date(r.retry_at)
                  : "—",
          },
        ]}
      />
    </DetailSection>
  );
}
