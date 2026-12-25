"use client";

import { Summary as CostSummary } from "@/components/costs/summary";
import { visit, replacePage } from "@/lib/navigation";
import { requestLink } from "@/components/monitoring/links";
import { Badge, Button, Link } from "@/ui/atoms";
import { tokenState } from "@/components/token-state";
import { useEffect, useState } from "react";
import { KeyRound, Pause, Play, RefreshCw } from "lucide-react";
import { Table } from "@/ui/organisms/table";
import { Confirm } from "@/ui/organisms/confirm";
import { Edit } from "@/components/resources/edit";
import { DetailList } from "@/ui/organisms/detail";
import { Missing } from "@/components/resources/missing";
import { recordId, type View } from "@/components/resources/records";
import { Panel } from "@/components/workspace/panel";
import type { Context } from "@/components/workspace/context";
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

export function TokenContent({
  ctx,
  view,
}: Readonly<{ ctx: Context; view: View }>) {
  const { data, busy, options, run } = ctx;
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
  const scope = (t: TokenInfo) =>
    t.policy.connections
      ? t.policy.connections.map((x) => x.split("/")[1]).join(", ") || "None"
      : "All current and future";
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
        add="Add token"
        href="/tokens"
        rows={data.tokens}
        empty="Create a token for your first application."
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
          { label: "Provider accounts", value: scope },
          {
            label: "Last request",
            value: (t) => t.last_used ?? 0,
            render: (t) => (t.last_used ? date(t.last_used) : "Never"),
          },
          {
            label: "Actions",
            rowAction: true,
            render: (t) => actions(t, true),
          },
        ]}
      />
    );
  const t = data.tokens.find((n) => n.id === recordId());
  if (view !== "add" && !t) return <Missing href="/tokens" />;
  if (view === "add" || view === "edit")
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
  const p = t.policy;
  return (
    <Panel title={t.name}>
      <CostSummary filters={{ token: t.id, group: "model" }} showTop />
      <Link href={requestLink({ token_id: t.id })}>View requests</Link>
      <div className="record-head">
        {badge(t)}
        {actions(t)}
      </div>
      <DetailList
        className="facts"
        items={[
          [
            "Project",
            t.project === personal ? "Personal workspace" : t.project,
          ],
          [
            "Alias access",
            p.aliases
              ? p.aliases.join(", ") || "No aliases"
              : "Direct models and aliases",
          ],
          ["Provider accounts", scope(t)],
          ["Models", p.models?.join(", ") ?? "All enabled"],
          ["Created", date(t.created)],
          ["Expiration", p.expires ? date(p.expires) : "No expiration"],
          ["Last request", t.last_used ? date(t.last_used) : "Never"],
          ["Inference requests", t.requests.toLocaleString()],
          ["Requests per minute", p.rpm ?? "Project rate"],
          [
            "Tokens this " + p.period,
            t.used.toLocaleString() +
              (p.budget ? " / " + p.budget.toLocaleString() : ""),
          ],
          ["Unreported requests", t.unreported],
        ]}
      />
    </Panel>
  );
}
