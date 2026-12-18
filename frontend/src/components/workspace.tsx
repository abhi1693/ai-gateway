"use client";
import { useEffect, useState, type ReactNode } from "react";
import {
  ArrowLeft,
  Cable,
  Layers,
  Boxes,
  KeyRound,
  LogOut,
  ShieldCheck,
} from "lucide-react";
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
  ["Providers", "/providers", Cable],
  ["Pools", "/pools", Layers],
  ["Models", "/models", Boxes],
  ["API tokens", "/tokens", KeyRound],
] as const;
export type Context = {
  data: WorkspaceInfo;
  options: RequestInit;
  busy: boolean;
  run: (task: () => Promise<unknown>, notice: string) => Promise<void>;
};
export function Workspace({
  title,
  description,
  page,
  children,
}: {
  title: (typeof links)[number][0];
  description: string;
  page?: string;
  children: (ctx: Context) => ReactNode;
}) {
  const client = useQueryClient();
  const workspace = useGetWorkspace();
  const { data } = workspace;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 401) {
      client.clear();
      location.replace("/");
      return;
    }
    setError(
      e instanceof ApiError
        ? e.message
        : "Could not reach AI Router. Please try again.",
    );
  }
  useEffect(() => {
    document.title = (page ?? title) + " · AI Router";

    function restore(e: PageTransitionEvent) {
      if (e.persisted) location.reload();
    }
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, [title, page]);
  useEffect(() => {
    if (workspace.error) fail(workspace.error);
  }, [workspace.error]);
  const href = links.find(([label]) => title === label)![1];
  const options = { headers: { "X-CSRF-Token": data?.csrf_token ?? "" } };
  const logout = useSignOut({ request: options });
  async function run(task: () => Promise<unknown>, message: string) {
    if (busy) return;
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
      fail(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="shell">
      <a className="skip" href="#content">
        Skip to content
      </a>
      <aside>
        <Brand />
        <div className="eyebrow">Workspace</div>
        <nav aria-label="Workspace">
          {links.map(([label, url, Icon]) => (
            <a
              key={url}
              aria-current={label === title ? "page" : undefined}
              href={url}
            >
              <Icon />
              {label}
            </a>
          ))}
        </nav>
        <footer>
          {data && (
            <>
              <small>Workspace ID</small>
              <code>{data.owner}</code>
              <button
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    await logout.mutateAsync();
                    client.clear();
                    location.replace("/");
                  }, "")
                }
              >
                <LogOut />
                Sign out
              </button>
            </>
          )}
        </footer>
      </aside>
      <main id="content">
        <header>
          <span>
            Workspace &nbsp; / &nbsp; <b>{title}</b>
          </span>
          <small>
            <ShieldCheck /> Private workspace
          </small>
        </header>
        <div className="content">
          {page && (
            <a className="back-link" href={href}>
              <ArrowLeft />
              {title}
            </a>
          )}
          <h1>{page ?? title}</h1>
          <p>{description}</p>
          <div role="alert">{error}</div>
          <div role="status">{notice}</div>
          {data ? (
            children({ data, options, busy, run })
          ) : error ? (
            <button onClick={() => location.reload()}>Try again</button>
          ) : (
            <p>Opening workspace…</p>
          )}
        </div>
      </main>
    </div>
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
