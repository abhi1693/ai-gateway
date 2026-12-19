import type { Overview } from "@/lib/api/generated";
import { date, ms, number } from "./shared";
export function Trend({ data }: { data: Overview }) {
  const max = Math.max(1, ...data.trend.map((x) => x.requests));
  const stamp = (n: number) =>
    new Date(n * 1000).toLocaleString(
      undefined,
      data.period === "7d" || data.period === "30d"
        ? { day: "numeric", month: "short" }
        : { hour: "2-digit", minute: "2-digit" },
    );
  return (
    <figure className="monitor-chart">
      <figcaption>
        <h2>Finished requests</h2>
        <div className="monitor-legend">
          <span>Completed</span>
          <span>Other outcomes</span>
        </div>
      </figcaption>
      <div className="monitor-plot" aria-hidden>
        <div className="monitor-axis">
          <span>{number(max)}</span>
          <span>0</span>
        </div>
        {data.trend.map((p, i) => (
          <div
            className="monitor-bin"
            key={p.start}
            title={
              date(Math.max(p.start, data.start)) +
              " · " +
              number(p.completed) +
              " completed · " +
              number(p.failed) +
              " other"
            }
          >
            <span style={{ height: (p.failed / max) * 100 + "%" }} />
            <span style={{ height: (p.completed / max) * 100 + "%" }} />
            {(i === 0 ||
              i === data.trend.length - 1 ||
              i === Math.floor(data.trend.length / 2)) && (
              <small>{stamp(Math.max(p.start, data.start))}</small>
            )}
          </div>
        ))}
      </div>
      <details>
        <summary>View interval data</summary>
        <table aria-label="Finished requests by interval">
          <thead>
            <tr>
              {["From", "Completed", "Other", "p95"].map((v) => (
                <th scope="col" key={v}>
                  {v}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.trend.map((p) => (
              <tr key={p.start}>
                <th scope="row">{date(Math.max(data.start, p.start))}</th>
                <td>{number(p.completed)}</td>
                <td>{number(p.failed)}</td>
                <td>{ms(p.p95_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
