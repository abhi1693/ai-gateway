"use client";

import { useEffect, useState } from "react";
import { confirmed, notifyError } from "@/ui/feedback";
import { ErrorToast } from "@/ui/organisms/notifications";
import { PageHeader } from "@/ui/organisms/page-header";
import { WorkspaceLayout } from "@/ui/templates/workspace-layout";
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
import { useAccountSwitcher } from "@/features/account/sign-ins/use-account-switcher";
import { Brand } from "@/ui/molecules/brand";
import {
  sections,
  links,
  type AccountProps,
  type WorkspaceProps,
} from "./context";

function describe(e: unknown) {
  return e instanceof ApiError
    ? e.message
    : "Could not reach AI Gateway. Please try again.";
}
function sectionHref(title: AccountProps["title"] | WorkspaceProps["title"]) {
  if (title === "Activity") return "/overview";
  return title === "Providers"
    ? "/providers"
    : links.find(([section]) => section === title)?.[1];
}

// The static export has no active account or workspace. Only expose scoped
// data, including the tab title, once both responses match the current URL.
function activeWorkspace(account?: AccountInfo, data?: WorkspaceInfo) {
  if (!account || !data || account.csrf_token !== data.csrf_token) return;
  if (data.owner !== workspaceId()) return;
  return account.workspaces.find((item) => item.id === data.owner);
}

function pageHeading(
  { page, title }: WorkspaceProps | AccountProps,
  data?: WorkspaceInfo,
) {
  if (typeof page === "function") return data ? page(data) : title;
  return page ?? title;
}

function Opening({
  scoped,
  error,
  mismatch,
}: Readonly<{
  scoped: boolean;
  error: string;
  mismatch: boolean;
}>) {
  const area = scoped ? "workspace" : "account";
  if (!error && !mismatch) {
    return (
      <main className="opening">
        <p>Opening {area}…</p>
      </main>
    );
  }
  return (
    <main className="opening">
      {error ? (
        <>
          <ErrorToast message={error} />
          <p>Unable to open {area}.</p>
        </>
      ) : (
        <p role="alert">
          Your workspace or session changed. Refresh to continue.
        </p>
      )}
      <Button onClick={() => location.reload()}>Try again</Button>
      <Link href="/account/workspaces">Workspaces</Link>
    </main>
  );
}

export function Shell(
  props:
    | (AccountProps & { scope: "account" })
    | (WorkspaceProps & { scope: "workspace" }),
) {
  const { title, action, description } = props;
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
  const active = scoped
    ? activeWorkspace(account.data, workspace.data)
    : undefined;
  const data = active ? workspace.data : undefined;
  const destinations = scoped ? links : sections;
  const resolved = pageHeading(props, data);
  const heading = typeof resolved === "string" ? resolved : resolved.title;
  const [busy, setBusy] = useState(false);

  const failure = account.error ?? workspace.error;
  const error = failure ? describe(failure) : "";
  const loaded = !!account.data && (!scoped || !!workspace.data);
  const tabTitle =
    loaded || error
      ? [heading, active?.name, "AI Gateway"].filter(Boolean).join(" · ")
      : "AI Gateway";
  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 401) {
      client.clear();
      location.replace("/");
      return;
    }
    const message = describe(e);
    notifyError(message);
    return message;
  }
  useEffect(() => {
    document.title = tabTitle;
    function restore(e: PageTransitionEvent) {
      if (e.persisted) location.reload();
    }
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, [tabTitle]);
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

    try {
      await task();
      confirmed(message);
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
  if (!account.data || (scoped && !data)) {
    return <Opening scoped={scoped} error={error} mismatch={loaded} />;
  }
  const section = sectionHref(title);
  const shared = { account: account.data, options, busy, run };
  const pageAction = () => {
    if (typeof resolved === "object") return resolved.action;
    return typeof action === "function" ? data && action(data) : action;
  };
  return (
    <WorkspaceLayout
      links={destinations}
      current={title}
      brand={<Brand />}
      accountControl={switcher.trigger}
      workspace={active?.name}
      choices={account.data.workspaces.map((w) => {
        return {
          id: w.id,
          label: w.name,
          current: w.id === active?.id,
          isDefault: w.is_default,
          href: workspaceHref(w.id, section),
        };
      })}
    >
      {switcher.dialog}
      {!props.customHeader && (
        <PageHeader
          title={heading}
          parent={heading !== title ? parent : undefined}
          icon={typeof resolved === "object" && resolved.icon}
          action={pageAction()}
        />
      )}
      {description && <p>{description}</p>}
      <ErrorToast message={error} />
      {props.scope === "account"
        ? props.children({ ...shared, data: account.data })
        : data && props.children({ ...shared, data })}
    </WorkspaceLayout>
  );
}
