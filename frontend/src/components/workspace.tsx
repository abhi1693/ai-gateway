"use client";
import { useEffect, useState, type ReactNode } from "react";
import {
  Activity,
  Box,
  CircleUserRound,
  KeyRound,
  Layers,
  LayoutDashboard,
  ListChecks,
  ListFilter,
  MessagesSquare,
  Plug,
  Server,
  Route,
  PanelsTopLeft,
  Wallet,
} from "lucide-react";
import { PageHeader, WorkspaceLayout } from "@/ui/templates/workspace-layout";
import { Button, Link } from "@/ui/atoms";
import {
  useGetAccount,
  useGetWorkspace,
  getListModelsQueryKey,
  type AccountInfo,
  type WorkspaceInfo,
} from "@/lib/api/generated";
import { useQueryClient } from "@tanstack/react-query";
import { poll } from "@/lib/api/polling";
import { ApiError } from "@/lib/api/request";
import { workspaceHref, workspaceId } from "@/lib/navigation";
import { useAccountSwitcher } from "./account/sign-ins";
import { Brand } from "./brand";

const sections = [
  ["Workspaces", "/account/workspaces", PanelsTopLeft],
  ["Profile", "/account/profile", CircleUserRound],
  ["Activity", "/account/activity", Activity],
  ["Logs", "/account/logs", ListFilter],
  ["Budgets", "/account/budgets", Wallet],
  ["Providers", "/account/providers", Server],
  ["Models", "/account/models", Box],
] as const;
const links = [
  ["Overview", "/overview", LayoutDashboard],
  ["Playground", "/playground", MessagesSquare],
  ["Logs", "/logs", ListFilter],
  ["Jobs", "/jobs", ListChecks],
  ["Budgets", "/budgets", Wallet],
  ["Provider accounts", "/providers/connections", Plug],
  ["Pools", "/pools", Layers],
  ["Routes", "/routes", Route],
  ["Models", "/models", Box],
  ["API tokens", "/tokens", KeyRound],
] as const;

type Session = {
  account: AccountInfo;
  options: RequestInit;
  busy: boolean;
  run: (
    task: () => Promise<unknown>,
    notice: string,
  ) => Promise<string | undefined>;
};
export type Context = Session & { data: WorkspaceInfo };
export type AccountContext = Session & { data: AccountInfo };
type Common = { description?: string; customHeader?: boolean };
type AccountProps = Common & {
  title: (typeof sections)[number][0];
  page?: string;
  action?: ReactNode;
  children: (ctx: AccountContext) => ReactNode;
};
type Heading = { title: string; icon: ReactNode; action?: ReactNode };
type WorkspaceProps = Common & {
  pollWorkspace?: boolean;
  title: (typeof links)[number][0];
  action?: ReactNode | ((data: WorkspaceInfo) => ReactNode);
  page?: string | ((data: WorkspaceInfo) => string | Heading);
  children: (ctx: Context) => ReactNode;
};
export function Account(props: AccountProps) {
  return <Shell {...props} scope="account" />;
}
export function Workspace(props: WorkspaceProps) {
  return <Shell {...props} scope="workspace" />;
}
function Shell(
  props:
    | (AccountProps & { scope: "account" })
    | (WorkspaceProps & { scope: "workspace" }),
) {
  const { title, page, action, description } = props;
  const client = useQueryClient();
  const account = useGetAccount({ query: poll(60_000) });
  const scoped = props.scope === "workspace";
  const workspace = useGetWorkspace({
    query: {
      enabled: scoped,
      ...(props.scope === "workspace" && props.pollWorkspace
        ? poll(30_000)
        : {}),
    },
  });
  const data = workspace.data;
  const active = scoped
    ? account.data?.workspaces.find(
        (w) => w.id === data?.owner && w.id === workspaceId(),
      )
    : undefined;
  const destinations = scoped ? links : sections;
  const resolved =
    typeof page === "function" ? (data ? page(data) : title) : (page ?? title);
  const heading = typeof resolved === "string" ? resolved : resolved.title;
  const [busy, setBusy] = useState(false);
  const [actionError, setError] = useState("");
  const [notice, setNotice] = useState("");
  function describe(e: unknown) {
    return e instanceof ApiError
      ? e.message
      : "Could not reach AI Gateway. Please try again.";
  }
  const failure = account.error ?? workspace.error;
  const error = failure ? describe(failure) : actionError;
  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 401) {
      client.clear();
      location.replace("/");
      return;
    }
    const message = describe(e);
    setError(message);
    return message;
  }
  useEffect(() => {
    document.title = [heading, active?.name, "AI Gateway"]
      .filter(Boolean)
      .join(" · ");
    function restore(e: PageTransitionEvent) {
      if (e.persisted) location.reload();
    }
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, [heading, active?.name]);
  useEffect(() => {
    if (failure instanceof ApiError && failure.status === 401) {
      client.clear();
      location.replace("/");
    }
  }, [failure, client]);
  const parent = destinations.find(([label]) => title === label);
  const options = {
    headers: { "X-CSRF-Token": account.data?.csrf_token ?? "" },
  };
  const switcher = useAccountSwitcher(account.data, busy);
  async function run(task: () => Promise<unknown>, message: string) {
    if (busy) return "A request is already in progress.";
    setBusy(true);
    setNotice("");
    setError("");
    try {
      await task();
      setNotice(message);
      await Promise.all([
        client.invalidateQueries({ queryKey: account.queryKey }),
        ...(scoped
          ? [
              client.invalidateQueries({ queryKey: workspace.queryKey }),
              client.invalidateQueries({ queryKey: getListModelsQueryKey() }),
            ]
          : []),
      ]);
    } catch (e) {
      return fail(e);
    } finally {
      setBusy(false);
    }
  }
  // The export has no session or workspace path at build time. Render scoped
  // links only once both responses are bound to the current signed-in account.
  if (
    !account.data ||
    (scoped &&
      (!data || !active || data.csrf_token !== account.data.csrf_token))
  ) {
    return (
      <main className="opening">
        {error || (account.data && data) ? (
          <>
            <p role="alert">
              {error ||
                "Your workspace or session changed. Refresh to continue."}
            </p>
            <Button onClick={() => location.reload()}>Try again</Button>
            <Link href="/account/workspaces">Workspaces</Link>
          </>
        ) : (
          <p>{scoped ? "Opening workspace…" : "Opening account…"}</p>
        )}
      </main>
    );
  }
  const shared = { account: account.data, options, busy, run };
  return (
    <WorkspaceLayout
      links={destinations}
      current={title}
      brand={<Brand />}
      accountControl={switcher.trigger}
      workspace={active?.name}
      choices={account.data.workspaces.map((w) => ({
        id: w.id,
        label: w.name,
        current: w.id === active?.id,
        isDefault: w.is_default,
        href: workspaceHref(
          w.id,
          title === "Activity"
            ? "/overview"
            : title === "Providers"
              ? "/providers"
              : links.find(([section]) => section === title)?.[1],
        ),
      }))}
    >
      {switcher.dialog}
      {!props.customHeader && (
        <PageHeader
          title={heading}
          parent={heading !== title ? parent : undefined}
          icon={typeof resolved === "object" && resolved.icon}
          action={
            typeof resolved === "object"
              ? resolved.action
              : typeof action === "function"
                ? data && action(data)
                : action
          }
        />
      )}
      {description && <p>{description}</p>}
      <div role="alert">{error}</div>
      <div role="status">{notice || switcher.notice}</div>
      {props.scope === "account"
        ? props.children({ ...shared, data: account.data })
        : data && props.children({ ...shared, data })}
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
