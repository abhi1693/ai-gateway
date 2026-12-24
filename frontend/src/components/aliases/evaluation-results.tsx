import { Disclosure } from "@/ui/molecules/disclosure";
import { Link } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import type { Row } from "./evaluation";
import { EvaluationSummary } from "./evaluation-summary";

export function EvaluationResults({
  rows,
  live,
  name,
}: Readonly<{
  rows: Row[];
  live: boolean;
  name: string;
}>) {
  return (
    <>
      {" "}
      <div className="row">
        <h3>{live ? "Comparison" : "Compatibility"}</h3>
        <Link
          variant="secondary"
          download={name + "-results.json"}
          href={
            "data:application/json;charset=utf-8," +
            encodeURIComponent(JSON.stringify(rows, null, 2))
          }
        >
          Export results
        </Link>
      </div>
      {live && <EvaluationSummary rows={rows} />}
      <Table
        label="trial results"
        rows={rows}
        empty="No results."
        columns={[
          {
            label: "Case",
            value: (r) => r.example,
            render: (r) => r.example + " · Run " + r.repeat,
          },
          {
            label: "Target",
            value: (r) => r.target,
            render: (r) => (
              <>
                {r.target}
                <small>
                  {[r.model, r.variant].filter(Boolean).join(" · ")}
                </small>
              </>
            ),
          },
          {
            label: "Outcome",
            render: (r) => {
              function decision() {
                if (r.accepted) return live ? "Accepted" : "Compatible";
                return "Rejected";
              }
              return r.error || decision();
            },
          },
          {
            label: "Time",
            value: (r) => r.elapsed_ms,
            render: (r) => r.elapsed_ms + " ms",
          },
          {
            label: "Details",
            render: (r) =>
              r.preflight ? (
                <Disclosure summary="Inspect">
                  <pre>{JSON.stringify(r.preflight, null, 2)}</pre>
                </Disclosure>
              ) : (
                <small>{r.trace_id ?? "—"}</small>
              ),
          },
        ]}
      />
    </>
  );
}
