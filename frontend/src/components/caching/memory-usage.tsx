import type { ConnectionInfo } from "@/lib/api/generated";
import { Progress } from "@/ui/atoms";
import { bytes } from "./policy";

export function MemoryUsage({ row }: Readonly<{ row: ConnectionInfo }>) {
  const used = row.usage.size ?? 0;
  return (
    <div className="cache-meter">
      <small>
        {bytes(used)} of {bytes(row.capacity_bytes)}
      </small>
      <Progress
        label={row.name + " memory usage"}
        value={(100 * used) / row.capacity_bytes}
        tone="normal"
      />
    </div>
  );
}
