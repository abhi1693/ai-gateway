"use client";

import { setupAuthorization, setupPath } from "../workspace/setup-path";
import { confirmed, notifyError } from "@/ui/feedback";
import { references } from "@/features/aliases/graph";
import { AliasLinks } from "@/features/aliases/alias-links";
import { Summary as CostSummary } from "@/features/costs/summary";
import { replacePage, scopedHref } from "@/lib/navigation";
import { DetailHeader, DetailList, DetailSection } from "@/ui/organisms/detail";
import { OpenPlayground } from "@/features/playground/open-playground";
import { Link } from "@/ui/atoms";
import { ProviderIcon } from "./provider-icon";
import {
  getConnections,
  source,
  subscription,
  href,
  type Connection,
} from "./connections";
import { PageHeader } from "@/ui/organisms/page-header";
import { SavedConnectionCheck } from "./saved-connection-check";
import { ProviderModels } from "./provider-models";
import { CopyField } from "@/ui/molecules/fields";
import { CircuitStatus } from "./circuit-status";
import { ConnectionUsage } from "./connection-usage";
import { Features } from "@/features/features/features";
import { useEffect } from "react";
import { Plug } from "lucide-react";
import { Confirm } from "@/ui/organisms/confirm";
import { Edit } from "@/features/resources/edit";
import { Missing } from "@/features/resources/missing";
import { recordId, type View } from "@/features/resources/records";
import { canManage, type Context } from "@/features/workspace/context";
import {
  useDeleteProvider,
  useDisconnectSubscription,
} from "@/lib/api/generated";
import { ProviderDirectory } from "./provider-directory";
import { ProviderAccounts } from "./provider-accounts";
import { providerGroups, groupHref } from "./directory";
import { Connect } from "./connect";

function useAuthorizationNotice(view: View, data: Context["data"]) {
  useEffect(() => {
    const url = new URL(location.href);
    const error = url.searchParams.get("oauth");
    if (error && setupAuthorization(false)) {
      if (error === "connected") {
        location.replace(scopedHref("/overview"));
        return;
      }
      if (error === "failed" || error === "openrouter_failed") {
        location.replace(scopedHref(setupPath + "?failed=1"));
        return;
      }
    }
    if (
      view === "detail" &&
      (error === "connected" || error === "reconnected")
    ) {
      url.searchParams.delete("oauth");
      history.replaceState(null, "", url);
      if (
        getConnections(data).some(
          (c) => c.kind === "oauth" && scopedHref(href(c)) === url.pathname,
        )
      ) {
        confirmed(
          error === "connected"
            ? "Provider connected."
            : "Provider reconnected.",
        );
      }
      return;
    }
    if (view !== "list") return;
    if (error === "failed" || error === "openrouter_failed") {
      notifyError(
        error === "failed"
          ? "Google authorization failed or was cancelled. Check your Cloud project and try again."
          : "OpenRouter authorization failed or was cancelled. Start again to connect your account.",
      );
      history.replaceState(null, "", scopedHref("/providers/connections"));
    }
  }, [view, data]);
}

function RegistrationWarning({
  data,
  accounts,
}: Readonly<{ data: Context["data"]; accounts: Connection[] }>) {
  const missing = accounts.filter(
    (c) =>
      source(c) === "provider" &&
      !c.id.startsWith("custom-") &&
      !data.provider_catalog.some((choice) => choice.id === c.id),
  );
  if (!missing.length) return null;
  return (
    <p role="alert" className="detail-note">
      Provider not registered for {missing.map((c) => c.name).join(", ")}. This
      gateway build cannot apply native catalog rates. Restore provider support
      before sending more requests.
    </p>
  );
}

export function ProviderContent({
  ctx,
  view,
}: Readonly<{ ctx: Context; view: View }>) {
  const { data, options, busy, run } = ctx;

  const remove = useDeleteProvider({ request: options });
  const disconnect = useDisconnectSubscription({ request: options });

  useAuthorizationNotice(view, data);
  const connections = getConnections(data);
  const params = new URLSearchParams(location.search);
  const group = params.has("provider")
    ? providerGroups(data).find((p) => p.id === params.get("provider"))
    : undefined;
  const editable = canManage(data.role);
  if (!editable && (view === "add" || view === "edit"))
    return <Link href="/providers/connections">View provider accounts</Link>;
  function actions(c: Connection, compact = false) {
    return (
      <div className="actions">
        {!compact && c.id !== "typesafe" && (
          <OpenPlayground variant="primary" account={c.name} />
        )}
        {editable && <Edit href={href(c)} name={c.name} compact={compact} />}
        {editable && c.kind !== "managed" && (
          <Confirm
            label="Disconnect"
            title={"Disconnect " + c.name + "?"}
            compact={compact}
            busy={busy}
            action={() =>
              run(async () => {
                await (subscription(c) ? disconnect : remove).mutateAsync({
                  name: c.name,
                });
                if (!compact) replacePage(groupHref(c.id));
              }, "Provider account disconnected.")
            }
          >
            {subscription(c)
              ? "This removes the saved ChatGPT login and stops active requests."
              : "This removes the provider account, its stored credentials and its model rules."}{" "}
            Applications using this provider account will lose access.
          </Confirm>
        )}
      </div>
    );
  }
  if (view === "add") {
    const choice = group?.choice;
    const method = choice?.methods.find((m) => m === params.get("method"));
    return (
      <Connect
        ctx={ctx}
        initial={choice ? { provider: choice, method } : undefined}
      />
    );
  }
  if (view === "list")
    return (
      <>
        {group ? (
          <>
            {" "}
            <RegistrationWarning data={data} accounts={group.accounts} />
            <ProviderAccounts
              group={group}
              data={data}
              actions={(c) => actions(c, true)}
            />
          </>
        ) : (
          <>
            <PageHeader
              title="Provider accounts"
              action={
                <Link variant="secondary" href="/providers">
                  Provider catalog
                </Link>
              }
            />
            <RegistrationWarning data={data} accounts={connections} />
            <ProviderDirectory data={data} />
          </>
        )}
      </>
    );
  const c = connections.find(
    (c) => href(c) === "/providers/connections/" + recordId(),
  );
  if (!c) return <Missing href="/providers/connections" />;
  const choice = data.provider_catalog.find((p) => p.id === c.id);
  if (view === "detail")
    return <ProviderDetails ctx={ctx} connection={c} actions={actions(c)} />;
  if (c.kind === "managed")
    return (
      <>
        <DetailHeader
          back={{ href: href(c), label: c.name }}
          title={"Edit " + c.name}
          icon={<ProviderIcon id={c.id} />}
        />
        <SavedConnectionCheck ctx={ctx} account={c.name} />
        <Features ctx={ctx} name={c.name} edit />
      </>
    );
  return choice?.methods.includes(c.kind) ? (
    <Connect
      ctx={ctx}
      initial={{ provider: choice, method: c.kind, editing: c.name }}
    />
  ) : (
    <p>Account settings are unavailable for this provider.</p>
  );
}

function ProviderDetails({
  ctx,
  connection: c,
  actions,
}: Readonly<{
  ctx: Context;
  connection: Connection;
  actions: React.ReactNode;
}>) {
  const { data } = ctx;
  const details = source(c) === "provider" ? data.providers[c.name] : undefined;
  const accountName = c.name;
  const aliases = references(data.aliases, c.name);
  const projects = Object.keys(data.projects).filter(
    (n) =>
      data.projects[n].includes(details ? accountName : "codex") &&
      (!data.pins[n] || details || data.pins[n] === c.name),
  );
  const videoStatus = details?.video_generation ? "Enabled" : "Disabled";
  function breakerStatus() {
    if (data.features[accountName]?.circuit_breaker?.enabled === false)
      return "Off";
    return data.features[accountName]?.circuit_breaker?.scope === "connection"
      ? "Per connection"
      : "Per model";
  }
  return (
    <>
      <DetailHeader
        title={c.name}
        icon={<ProviderIcon id={c.id} />}
        back={{ href: groupHref(c.id), label: c.brand + " accounts" }}
        actions={actions}
      >
        <span>{c.brand}</span>
        <span>{c.auth}</span>
      </DetailHeader>
      <RegistrationWarning data={data} accounts={[c]} />
      {data.connection_ids?.[accountName] && (
        <CostSummary
          showTop
          filters={{
            connection: data.connection_ids[accountName],
            group: "model",
          }}
        />
      )}
      <div className="detail-layout">
        <div className="detail-stack">
          <CircuitStatus rows={data.circuits?.[accountName]} />
          <ConnectionUsage name={accountName} />
          <ProviderModels accounts={[c]} data={data} individual />
        </div>
        <div className="detail-stack">
          <DetailSection title="Connection settings" icon={Plug}>
            <DetailList
              omitEmpty
              items={[
                ...(details
                  ? [
                      [
                        "API base URL",
                        <CopyField
                          inline
                          key="url"
                          label="API base URL"
                          value={details.base_url}
                        />,
                      ] as [string, React.ReactNode],
                    ]
                  : []),
                [
                  "X-AI-Provider",
                  <CopyField
                    inline
                    key="id"
                    label="X-AI-Provider"
                    value={accountName}
                  />,
                ],
                ["Aliases", <AliasLinks key="aliases" names={aliases} />],
                ["Concurrent requests", details?.concurrency],
                ["Circuit breaker", breakerStatus()],
                ["Named projects", projects.join(", ") || "None"],
                ["Disabled models", data.disabled[accountName]?.length ?? 0],
                ...(details?.video_generation != null
                  ? [["Video generation", videoStatus] as [string, string]]
                  : []),
              ]}
            />
            {canManage(data.role) && (
              <SavedConnectionCheck ctx={ctx} account={c.name} />
            )}
          </DetailSection>
          <Features ctx={ctx} name={accountName} />
        </div>
      </div>
    </>
  );
}
