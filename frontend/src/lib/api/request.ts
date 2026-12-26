import { workspaceId } from "../navigation";
import type { ErrorDetail } from "./generated";

// A full navigation creates a new query cache and a new binding. Old tabs
// must never render a response belonging to a freshly switched cookie.
let binding: string | undefined;

export class ApiError extends Error implements ErrorDetail {
  readonly detail: string;
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.detail = message;
  }
}
// Share credentials and per-tab workspace binding with streamed responses.
export async function workspaceFetch(
  url: string,
  options: RequestInit = {},
): Promise<Response> {
  const target = new URL(url, location.origin);
  if (
    target.origin !== location.origin ||
    !(
      target.pathname.startsWith("/api/") ||
      target.pathname.startsWith("/auth/")
    )
  )
    throw new ApiError(400, "Invalid API path.");
  const path = target.pathname + target.search;
  const headers = new Headers(options.headers);
  if (
    binding &&
    (options.method ?? "GET") === "GET" &&
    path.startsWith("/api/")
  ) {
    headers.set("X-CSRF-Token", binding);
  }
  if (/^\/api\/workspace(?:[/?]|$)/.test(path)) {
    const id = workspaceId();
    if (!id) throw new ApiError(400, "Select a workspace to continue.");
    headers.set("X-Workspace-ID", id);
  }
  return fetch(path, {
    ...options,
    headers,
    credentials: "same-origin",
    cache: "no-store",
  });
}

export async function request<T>(
  url: string,
  options: RequestInit = {},
): Promise<T> {
  const response = await workspaceFetch(url, options);
  if (!response.ok) {
    if (binding && response.status === 401 && url.startsWith("/api/")) {
      location.replace("/");
    }
    const body = await response.json().catch(() => null);
    function errorMessage() {
      if (typeof body?.detail === "string") return body.detail;
      return typeof body?.error?.message === "string"
        ? body.error.message
        : "Request failed. Check the form and try again.";
    }
    throw new ApiError(response.status, errorMessage());
  }
  if (
    response.status !== 204 &&
    response.headers.get("content-type")?.includes("application/json")
  ) {
    const data = await response.json();
    if (url === "/api/account" && data?.csrf_token) {
      binding ??= data.csrf_token;
      if (binding !== data.csrf_token) {
        location.replace("/");
        throw new ApiError(401, "Sign-in changed.");
      }
    }
    return data;
  }
  if (
    ["audio/mpeg", "audio/wav"].includes(
      response.headers.get("content-type") ?? "",
    )
  )
    return (await response.blob()) as T;
  return undefined as T;
}
