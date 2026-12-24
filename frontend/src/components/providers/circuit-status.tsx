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
            render: (r) => {
              function remedy() {
                if (r.reason === "authentication") return "Check credentials";
                return r.reason === "forbidden"
                  ? "Check access"
                  : label(r.reason);
              }
              return (
                <>
                  {remedy()}
                  {r.failures > 0 && (
                    <small>
                      {r.failures} {r.failures === 1 ? "failure" : "failures"}
                    </small>
                  )}
                </>
              );
            },
          },
          {
            label: "Next probe",
            render: (r) => {
              if (r.state === "half_open") return "Next request";
              if (r.retry_at) return date(r.retry_at);
              return "—";
            },
          },
        ]}
      />
    </DetailSection>
  );
}
