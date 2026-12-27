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
import {
  organizationHref,
  replacePage,
  workspaceHref,
  workspaceId,
} from "@/lib/navigation";
import { AccountControl } from "@/features/account/account-control";
import { useSessionChanges } from "@/features/account/session";
import { BrandMark } from "@/ui/molecules/brand";
import { accountHref, withInvitation } from "@/lib/account-scope";
import {
  accountSections,
  canManage,
  links,
  readOnly,
  sections,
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
  if (data.owner !== workspaceId() || data.role !== account.account.role)
    return;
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
      <Link href={organizationHref("/workspaces")}>Workspaces</Link>
    </main>
  );
}

type ShellProps =
  | (AccountProps & { scope: "account" })
  | (WorkspaceProps & { scope: "workspace" });

function usePageScope(props: ShellProps) {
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
  const failure = account.error ?? workspace.error;
  const revoked =
    failure instanceof ApiError && [401, 403, 404].includes(failure.status);
  const active =
    scoped && !revoked
      ? activeWorkspace(account.data, workspace.data)
      : undefined;
  const data = active ? workspace.data : undefined;
  return { scoped, account, workspace, failure, revoked, active, data };
}

export function Shell(props: ShellProps) {
  const { title, description } = props;
  const client = useQueryClient();
  const { scoped, account, workspace, failure, revoked, active, data } =
    usePageScope(props);
  const role = account.data?.account.role;
  const accountLinks = role ? accountSections(role) : sections;
  const destinations = scoped ? links : accountLinks;
  const resolved = pageHeading(props, data);
  const heading = typeof resolved === "string" ? resolved : resolved.title;
  const [busy, setBusy] = useState(false);

  const error = failure ? describe(failure) : "";
  const loaded = !!account.data && (!scoped || !!workspace.data);
  const tabTitle =
    loaded || error
      ? [heading, active?.name, "AI Gateway"].filter(Boolean).join(" · ")
      : "AI Gateway";
  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 401) {
      client.clear();
      location.replace(withInvitation("/"));
      return e.message;
    }
    const message = describe(e);
    notifyError(message);
    return message;
  }
  useEffect(() => {
    document.title = tabTitle;
  }, [tabTitle]);
  useEffect(() => {
    if (failure instanceof ApiError && failure.status === 401) {
      client.clear();
      location.replace(withInvitation("/"));
    }
  }, [failure, client]);
  const parent = destinations.find(([label]) => title === label);
  const options = {
    headers: { "X-CSRF-Token": account.data?.csrf_token ?? "" },
  };
  useSessionChanges();
  async function run(
    task: () => Promise<unknown>,
    message: string,
    destination?: string,
  ) {
    if (busy) return "A request is already in progress.";
    setBusy(true);

    try {
      await task();
      confirmed(message);
      if (destination) {
        replacePage(destination);
        return;
      }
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
  if (
    role === "billing" &&
    (scoped || !destinations.some(([name]) => name === title))
  ) {
    return (
      <main className="opening">
        <p>
          Your role only allows access to the member directory, costs and
          budgets.
        </p>
        <Link href={organizationHref("/workspaces")}>Workspaces</Link>
      </main>
    );
  }
  if (revoked || !account.data || (scoped && !data)) {
    return <Opening scoped={scoped} error={error} mismatch={loaded} />;
  }
  const section = sectionHref(title);
  const shared = { account: account.data, options, busy, run };
  if (props.scope === "account" && props.standalone) {
    return (
      <main>
        <ErrorToast message={error} />
        {props.children({ ...shared, data: account.data })}
      </main>
    );
  }
  if (props.scope === "workspace" && data && props.standalone) {
    return (
      <div key={account.data.account.id + "/" + role}>
        <ErrorToast message={error} />
        {props.children({ ...shared, data })}
      </div>
    );
  }
  const pageAction = () => {
    if (typeof resolved === "object") return resolved.action;
    if (props.scope === "account")
      return typeof props.action === "function"
        ? props.action(shared.account)
        : props.action;
    return typeof props.action === "function"
      ? data && props.action(data)
      : props.action;
  };
  return (
    <WorkspaceLayout
      key={account.data.account.id + "/" + role}
      links={destinations}
      current={title}
      accountControl={<AccountControl account={account.data} disabled={busy} />}
      scope={{
        mark: <BrandMark />,
        account: account.data.account.name,
        accounts: account.data.accounts.map((a) => ({
          id: a.id,
          label: a.name,
          own: a.own,
          current: a.id === account.data.account.id,
          href: accountHref(a.id),
        })),
        workspace: active?.name,
        canCreate: !!role && canManage(role),
        choices: account.data.workspaces.map((w) => ({
          id: w.id,
          label: w.name,
          current: w.id === active?.id,
          isDefault: w.is_default,
          href: workspaceHref(w.id, section),
        })),
      }}
    >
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
      {role && readOnly(role, title) && (
        <p className="read-only">
          You can view this page. Ask an owner or admin of{" "}
          {account.data.account.name} to make changes.
        </p>
      )}
      {props.scope === "account"
        ? props.children({ ...shared, data: account.data })
        : data && props.children({ ...shared, data })}
    </WorkspaceLayout>
  );
}
