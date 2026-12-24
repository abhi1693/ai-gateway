export function tidy(value: string) {
  const point = value.lastIndexOf(".");
  if (point < 0 || /\D/.test(value.slice(point + 1))) return value;
  let end = value.length;
  while (value[end - 1] === "0") end--;
  return value.slice(0, end === point + 1 ? point : end);
}

export function quotaWindow(minutes: number) {
  function period(count: number, unit: string) {
    return count + " " + unit + (count === 1 ? "" : "s");
  }
  if (minutes % 1440 === 0) return period(minutes / 1440, "day");
  if (minutes % 60 === 0) return period(minutes / 60, "hour");
  return period(minutes, "minute");
}

function percentLabel(value: number) {
  if (value > 0 && value < 0.1) return "<0.1%";
  return value.toLocaleString(undefined, { maximumFractionDigits: 1 }) + "%";
}

function usageTone(
  atLimit: boolean,
  percent: number,
): "limit" | "high" | "warning" | "normal" {
  if (atLimit) return "limit";
  if (percent >= 90) return "high";
  return percent >= 80 ? "warning" : "normal";
}

function usageStatus(
  used: number,
  limit: number,
  percent: number,
  quota: boolean,
) {
  if (quota) return used >= limit ? "At limit" : "";
  if (used > limit) return percentLabel(percent - 100) + " over";
  if (used === limit) return "At limit";
  if (percent > 99.94) return "<100% used";
  return percentLabel(percent) + " used";
}

export function usageSummary(used: number, limit: number, quota: boolean) {
  const percent = Number(((100 * used) / limit).toFixed(9));
  return {
    percent,
    tone: usageTone(used >= limit, percent),
    status: usageStatus(used, limit, percent, quota),
  };
}
