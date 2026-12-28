import { accountId, workspaceId } from "../navigation";
import { withInvitation } from "../account-scope";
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
  const account = accountId();
  if (account && /^\/api\/(?:account|workspace)(?:[/?]|$)/.test(path))
    headers.set("X-Account-ID", account);
  if (/^\/api\/workspace(?:[/?]|$)/.test(path)) {
    const id = workspaceId();
    if (!id) throw new ApiError(400, "Select a workspace to continue.");
    headers.set("X-Workspace-ID", id);
  } else if (/^\/api\/account(?:[/?]|$)/.test(path)) {
    const workspace = workspaceId();
    if (workspace) headers.set("X-Workspace-ID", workspace);
  }
  return fetch(path, {
    ...options,
    headers,
    credentials: "same-origin",
    cache: "no-store",
  });
}

async function apiFailure(url: string, response: Response) {
  if (binding && response.status === 401 && url.startsWith("/api/")) {
    location.replace(withInvitation("/"));
  }
  if (
    response.status === 403 &&
    url === "/api/account" &&
    response.headers.get("X-Organization-Required") === "true"
  ) {
    location.replace(withInvitation("/onboarding"));
  }
  if (
    response.status === 404 &&
    url === "/api/account" &&
    accountId() &&
    !workspaceId()
  ) {
    // Removed from the account this tab had open.
    location.replace(withInvitation("/"));
  }
  const body = await response.json().catch(() => null);
  function errorMessage() {
    if (typeof body?.detail === "string") return body.detail;
    return typeof body?.error?.message === "string"
      ? body.error.message
      : "Request failed. Check the form and try again.";
  }
  return new ApiError(response.status, errorMessage());
}

export async function request<T>(
  url: string,
  options: RequestInit = {},
): Promise<T> {
  const response = await workspaceFetch(url, options);
  if (!response.ok) throw await apiFailure(url, response);
  if (
    response.status !== 204 &&
    response.headers.get("content-type")?.includes("application/json")
  ) {
    const data = await response.json();
    if (
      (url === "/api/account" || url === "/api/onboarding") &&
      data?.csrf_token
    ) {
      binding ??= data.csrf_token;
      if (binding !== data.csrf_token) {
        location.replace(withInvitation("/"));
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
