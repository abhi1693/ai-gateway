"use client";
import { Summary as CostSummary } from "../costs/shared";

import { poll } from "@/lib/api/polling";
import { CircleUserRound } from "lucide-react";
import { Account } from "../workspace";
import { Badge, Icon, Link } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import { workspaceHref } from "@/lib/navigation";
import {
  useGetAccountTokens,
  type AccountInfo,
  type AccountToken,
} from "@/lib/api/generated";
import { date, Problem } from "../monitoring/shared";
import { workspaceName } from "../monitoring/report";
import { tokenState } from "../token-state";
import { Report } from "./activity";

function TokenInventory({ account }: { account: AccountInfo }) {
  const q = useGetAccountTokens({ query: poll(30_000) });
  const tokens = q.data ?? [];
  const now = Date.now() / 1000;
  const status = (t: AccountToken) => tokenState(t, now);
  const active = tokens.filter((t) => status(t) === "Active").length;
  const inactive = tokens.filter((t) =>
    ["Paused", "Expired"].includes(status(t)),
  ).length;
  return (
    <section className="account-panel account-tokens">
      <header className="usage-heading">
        <h2>
          API tokens <Badge muted>{tokens.length}</Badge>
        </h2>
      </header>
      <Problem error={q.error} />
      {q.isPending ? (
        <p>Loading API tokens…</p>
      ) : (
        q.data && (
          <>
            <dl className="token-highlights">
              <div>
                <dt>Active</dt>
                <dd>{active}</dd>
              </div>
              <div>
                <dt>Paused or expired</dt>
                <dd>{inactive}</dd>
              </div>
              {tokens.length > active + inactive && (
                <div>
                  <dt>Blocked or pending</dt>
                  <dd>{tokens.length - active - inactive}</dd>
                </div>
              )}
              {tokens.length > 0 && (
                <div>
                  <dt>Last created</dt>
                  <dd>{date(tokens[0].created)}</dd>
                </div>
              )}
            </dl>
            <Table<AccountToken>
              label="API tokens"
              rows={tokens}
              compact
              rowId={(r) => r.id}
              empty="Create an API token inside a workspace."
              columns={[
                {
                  label: "Name",
                  value: (t) => t.name,
                  render: (t) => (
                    <Link
                      href={workspaceHref(t.workspace_id, "/tokens/" + t.id)}
                    >
                      {t.name}
                    </Link>
                  ),
                },
                {
                  label: "Workspace",
                  value: (t) => workspaceName(account, t.workspace_id),
                  render: (t) => (
                    <Link href={workspaceHref(t.workspace_id, "/tokens")}>
                      {workspaceName(account, t.workspace_id)}
                    </Link>
                  ),
                },
                {
                  label: "Status",
                  value: status,
                  render: (t) => (
                    <Badge muted={status(t) !== "Active"}>{status(t)}</Badge>
                  ),
                },
                {
                  label: "Last used",
                  value: (t) => t.last_used ?? 0,
                  render: (t) => (t.last_used ? date(t.last_used) : "Never"),
                },
                {
                  label: "Created",
                  value: (t) => t.created,
                  render: (t) => date(t.created),
                },
              ]}
            />
          </>
        )
      )}
    </section>
  );
}

export function Profile() {
  return (
    <Account title="Profile">
      {(ctx) => (
        <div className="profile-layout">
          <header className="profile-identity">
            <Icon icon={CircleUserRound} />
            <div>
              <h2>
                {ctx.data.accounts.find((a) => a.id === ctx.data.active_account)
                  ?.label ||
                  ctx.data.name ||
                  "Personal account"}
              </h2>
              <small>
                {ctx.data.email ||
                  ctx.data.workspaces.length +
                    " " +
                    (ctx.data.workspaces.length === 1
                      ? "workspace"
                      : "workspaces")}
              </small>
            </div>
          </header>
          <CostSummary workspace={false} />
          <Report ctx={ctx} profile />
          <TokenInventory account={ctx.account} />
        </div>
      )}
    </Account>
  );
}
