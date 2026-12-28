"use client";

import { Summary as CostSummary } from "@/features/costs/summary";
import { visit, replacePage } from "@/lib/navigation";
import { requestLink } from "@/features/monitoring/links";
import { Badge, Button, Link } from "@/ui/atoms";
import { tokenState } from "@/lib/token-state";
import { useEffect, useState } from "react";
import { KeyRound, Pause, Play, RefreshCw } from "lucide-react";
import { Table } from "@/ui/organisms/table";
import { Confirm } from "@/ui/organisms/confirm";
import { Edit } from "@/features/resources/edit";
import { DetailList } from "@/ui/organisms/detail";
import { Missing } from "@/features/resources/missing";
import { recordId, type View } from "@/features/resources/records";
import { Panel } from "@/features/workspace/panel";
import { canManage, type Context } from "@/features/workspace/context";
import {
  useSetTokenStatus,
  useRotateToken,
  useRevokeToken,
  type TokenInfo,
  type TokenSecret as TokenSecretData,
} from "@/lib/api/generated";
import { personal } from "./token-fields";
import { TokenEditor } from "./token-editor";
import { TokenSecret } from "./token-secret";

import { date } from "@/ui/date";

const providerAccounts = (t: TokenInfo) =>
  t.policy.connections
    ? t.policy.connections.map((x) => x.split("/")[1]).join(", ") || "None"
    : "All current and future";

function TokenFacts({ token }: Readonly<{ token: TokenInfo }>) {
  const p = token.policy;
  return (
    <DetailList
      className="facts"
      items={[
        [
          "Project",
          token.project === personal ? "Personal workspace" : token.project,
        ],
        [
          "Alias access",
          p.aliases
            ? p.aliases.join(", ") || "No aliases"
            : "Direct models and aliases",
        ],
        ["Provider accounts", providerAccounts(token)],
        ["Models", p.models?.join(", ") ?? "All enabled"],
        ["Created", date(token.created)],
        ["Expiration", p.expires ? date(p.expires) : "No expiration"],
        ["Last request", token.last_used ? date(token.last_used) : "Never"],
        ["Inference requests", token.requests.toLocaleString()],
        ["Requests per minute", p.rpm ?? "Project rate"],
        [
          "Tokens this " + (p.period ?? "month"),
          token.used.toLocaleString() +
            (p.budget ? " / " + p.budget.toLocaleString() : ""),
        ],
        ["Unreported requests", token.unreported],
      ]}
    />
  );
}

export function TokenContent({
  ctx,
  view,
}: Readonly<{ ctx: Context; view: View }>) {
  const { data, busy, options, run } = ctx;
  const editable = canManage(data.role);
  const [secret, setSecret] = useState<TokenSecretData>();
  const rotate = useRotateToken({ request: options });
  const status = useSetTokenStatus({ request: options });
  const revoke = useRevokeToken({ request: options });
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 10000);
    return () => clearInterval(timer);
  }, []);
  const state = (t: TokenInfo) => tokenState(t, now);
  const href = (t: TokenInfo) => "/tokens/" + t.id;
  const badge = (t: TokenInfo) => (
    <Badge muted={state(t) !== "Active"}>{state(t)}</Badge>
  );
  function actions(t: TokenInfo, compact = false) {
    const identifier = t.id;
    return (
      <div className="actions">
        <Edit href={href(t)} name={t.name} compact={compact} />
        {!compact && state(t) !== "Expired" && (
          <>
            <Button
              disabled={busy}
              onClick={() =>
                void run(
                  () =>
                    status.mutateAsync({
                      identifier,
                      data: { paused: !t.policy.paused },
                    }),
                  t.policy.paused ? "Token resumed." : "Token paused.",
                )
              }
            >
              {t.policy.paused ? <Play /> : <Pause />}
              {t.policy.paused ? "Resume" : "Pause"}
            </Button>
            <Confirm
              busy={busy}
              label="Rotate"
              title={"Rotate " + t.name + "?"}
              icon={<RefreshCw />}
              action={() =>
                run(async () => {
                  try {
                    setSecret(await rotate.mutateAsync({ identifier }));
                  } finally {
                    rotate.reset();
                  }
                }, "Token rotated.")
              }
            >
              The current secret will stop working immediately. Update every
              application using it.
            </Confirm>
          </>
        )}
        <Confirm
          busy={busy}
          compact={compact}
          label="Revoke"
          title={"Revoke " + t.name + "?"}
          action={() =>
            run(async () => {
              await revoke.mutateAsync({ identifier });
              if (!compact) replacePage("/tokens");
            }, "Token revoked.")
          }
        >
          Applications using this token will permanently lose access. Pending
          jobs will be cancelled. Saved results stay in Jobs until they expire
          or you erase them.
        </Confirm>
      </div>
    );
  }
  if (secret)
    return (
      <TokenSecret
        value={secret.token}
        done={() => replacePage("/tokens/" + secret.id)}
      />
    );
  if (view === "list")
    return (
      <Table
        label="tokens"
        add={editable ? "Add token" : undefined}
        href="/tokens"
        rows={data.tokens}
        empty={
          editable
            ? "Create a token for your first application."
            : "No tokens yet."
        }
        columns={[
          {
            label: "Token",
            value: (t) => t.name,
            render: (t) => (
              <Link className="identity" href={href(t)}>
                <KeyRound />
                {t.name}
              </Link>
            ),
          },
          { label: "Status", value: state, render: badge },
          { label: "Provider accounts", value: providerAccounts },
          {
            label: "Last request",
            value: (t) => t.last_used ?? 0,
            render: (t) => (t.last_used ? date(t.last_used) : "Never"),
          },
          ...(editable
            ? [
                {
                  label: "Actions",
                  rowAction: true,
                  render: (t: TokenInfo) => actions(t, true),
                },
              ]
            : []),
        ]}
      />
    );
  const t =
    view === "add" ? undefined : data.tokens.find((n) => n.id === recordId());
  if (!editable && (view === "add" || view === "edit"))
    return <Link href="/tokens">View API tokens</Link>;
  if (view === "add" || (view === "edit" && t))
    return (
      <TokenEditor
        token={t}
        ctx={ctx}
        close={(value) => {
          if (value) setSecret(value);
          else visit(t ? href(t) : "/tokens");
        }}
      />
    );
  if (!t) return <Missing href="/tokens" />;
  return (
    <Panel title={t.name}>
      <CostSummary filters={{ token: t.id, group: "model" }} showTop />
      <Link href={requestLink({ token_id: t.id })}>View requests</Link>
      <div className="record-head">
        {badge(t)}
        {editable && actions(t)}
      </div>
      <TokenFacts token={t} />
    </Panel>
  );
}
