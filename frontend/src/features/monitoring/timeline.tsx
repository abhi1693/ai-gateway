"use client";

import type { Detail } from "@/lib/api/generated";
import { Table } from "@/ui/organisms/table";
import { label, ms } from "./format";

export function Timeline({ data }: Readonly<{ data: Detail }>) {
  const steps = [
    ...data.phases.map((p) => ({ ...p, caption: label(p.name), call: false })),
    ...data.calls.flatMap((c, i) =>
      c.start_ms != null && c.duration_ms != null && c.dispatched
        ? [
            {
              start_ms: c.start_ms,
              duration_ms: c.duration_ms,
              caption: i + 1 + ". " + label(c.role) + " · " + c.model,
              call: true,
            },
          ]
        : [],
    ),
  ].sort((a, b) => a.start_ms - b.start_ms);
  const end = Math.max(
    1,
    data.job.duration_ms ?? 0,
    ...steps.map((s) => s.start_ms + s.duration_ms),
  );
  return (
    <section className="trace-timeline">
      <div className="monitor-title">
        <h2>Timeline</h2>
        <small>First client output {ms(data.first_output_ms)}</small>
      </div>
      <p className="monitor-help">
        Times start at request arrival. Steps can overlap.
      </p>
      <Table
        label="Request timeline"
        rows={steps}
        empty="Timing data is unavailable for this execution."
        // Keep the complete timeline in chronological order.
        pager={null}
        columns={[
          { label: "Step", render: (step) => step.caption },
          { label: "Start", render: (step) => ms(step.start_ms) },
          { label: "Duration", render: (step) => ms(step.duration_ms) },
          {
            label: "0 – " + ms(end),
            render: (step) => (
              <div className="timeline-track" aria-hidden>
                <span
                  className={step.call ? "provider-step" : undefined}
                  style={{
                    insetInlineStart:
                      Math.min(99.6, (100 * step.start_ms) / end) + "%",
                    width: (100 * step.duration_ms) / end + "%",
                  }}
                />
              </div>
            ),
          },
        ]}
      />
    </section>
  );
}
