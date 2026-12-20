import { ApiError } from "./request";

export const liveInterval = 5_000;

export function nextPoll(error: unknown, interval = liveInterval) {
  if (
    error instanceof ApiError &&
    [400, 401, 403, 404, 422].includes(error.status)
  )
    return false;
  return error ? Math.max(30_000, interval) : interval;
}

export function poll(interval = liveInterval) {
  return {
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: "always" as const,
    refetchOnReconnect: "always" as const,
    retry: false,
    refetchInterval: ({ state }: { state: { error: unknown } }) =>
      nextPoll(state.error, interval),
  };
}

export const reportInterval = (period?: string) =>
  period === "30d" || period === "7d" ? 30_000 : 10_000;
