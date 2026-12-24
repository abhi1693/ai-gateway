import { date } from "./format";

export function Updated({ time }: Readonly<{ time?: number }>) {
  if (!time) return null;
  const stamp = new Date(time * 1000);
  return (
    <small className="monitor-updated" title={date(time)}>
      Updated{" "}
      <time dateTime={stamp.toISOString()}>{stamp.toLocaleTimeString()}</time>
    </small>
  );
}
