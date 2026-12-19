"use client";
import { useEffect, useState, type ReactNode } from "react";
import {
  Activity,
  ListChecks,
  Database,
  Plug,
  Layers,
  Box,
  Route,
  KeyRound,
} from "lucide-react";
import { PageHeader, WorkspaceLayout } from "@/ui/templates/workspace-layout";
import { Button } from "@/ui/atoms";
import {
  useGetWorkspace,
  useSignOut,
  getListModelsQueryKey,
  type WorkspaceInfo,
} from "@/lib/api/generated";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/request";
import { Brand } from "./brand";
const links = [
  ["Providers", "/providers", Database],
  ["Connections", "/providers/connections", Plug],
  ["Pools", "/pools", Layers],
  ["Routes", "/routes", Route],
  ["Models", "/models", Box],
  ["API tokens", "/tokens", KeyRound],
  ["Jobs", "/jobs", ListChecks],
  ["Monitoring", "/monitoring", Activity],
] as const;
export type Context = {
  data: WorkspaceInfo;
  options: RequestInit;
  busy: boolean;
  run: (
    task: () => Promise<unknown>,
    notice: string,
  ) => Promise<string | undefined>;
};
export function Workspace({
  title,
  description,
  action,
  page,
  children,
}: {
  title: (typeof links)[number][0];
  description?: string;
  action?: ReactNode | ((data: WorkspaceInfo) => ReactNode);
  page?: string | ((data: WorkspaceInfo) => string);
  children: (ctx: Context) => ReactNode;
}) {
  const client = useQueryClient();
  const workspace = useGetWorkspace();
  const { data } = workspace;
  const heading =
    typeof page === "function" ? (data ? page(data) : title) : (page ?? title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 401) {
      client.clear();
      location.replace("/");
      return;
    }
    const message =
      e instanceof ApiError
        ? e.message
        : "Could not reach AI Router. Please try again.";
    setError(message);
    return message;
  }
  useEffect(() => {
    document.title = heading + " · AI Router";

    function restore(e: PageTransitionEvent) {
      if (e.persisted) location.reload();
    }
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, [heading]);
  useEffect(() => {
    if (workspace.error) fail(workspace.error);
  }, [workspace.error]);
  const parent = links.find(([label]) => title === label);
  const options = { headers: { "X-CSRF-Token": data?.csrf_token ?? "" } };
  const logout = useSignOut({ request: options });
  async function run(task: () => Promise<unknown>, message: string) {
    if (busy) return "A request is already in progress.";
    setBusy(true);
    setNotice("");
    setError("");
    try {
      await task();
      setNotice(message);
      await Promise.all([
        client.invalidateQueries({ queryKey: workspace.queryKey }),
        client.invalidateQueries({ queryKey: getListModelsQueryKey() }),
      ]);
    } catch (e) {
      return fail(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <WorkspaceLayout
      links={links}
      current={title}
      brand={<Brand />}
      owner={data?.owner}
      busy={busy}
      logout={() =>
        void run(async () => {
          await logout.mutateAsync();
          client.clear();
          location.replace("/");
        }, "")
      }
    >
      <PageHeader
        title={heading}
        parent={page ? parent : undefined}
        action={data && (typeof action === "function" ? action(data) : action)}
      />
      {description && <p>{description}</p>}
      <div role="alert">{error}</div>
      <div role="status">{notice}</div>
      {data ? (
        children({ data, options, busy, run })
      ) : error ? (
        <Button onClick={() => location.reload()}>Try again</Button>
      ) : (
        <p>Opening workspace…</p>
      )}
    </WorkspaceLayout>
  );
}
export function Panel({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <section className="panel">
      <h2>{title}</h2>
      {children}
    </section>
  );
}
