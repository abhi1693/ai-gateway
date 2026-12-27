"use client";

import { useState } from "react";
import { Workspace } from "@/features/workspace/workspace";
import { type Context } from "@/features/workspace/context";
import { setupPath } from "@/features/workspace/setup-path";
import { availableTokens } from "@/features/playground/inference";
import { Progress, hasProvider } from "@/features/workspace/setup-progress";
import { Button, Link } from "@/ui/atoms";
import { Report } from "./report";

function Checklist({ ctx }: { readonly ctx: Context }) {
  const { data } = ctx;
  const key = "setup-dismissed:" + data.owner;
  const [hidden, setHidden] = useState(() => {
    try {
      return sessionStorage.getItem(key) === "1";
    } catch {
      return false;
    }
  });
  if (hidden) return null;
  return (
    <section className="setup setup-checklist">
      <h2>Set up this workspace</h2>
      <Progress step="provider" />
      <Link variant="primary" href={setupPath}>
        Resume setup
      </Link>
      <Button
        onClick={() => {
          setHidden(true);
          try {
            sessionStorage.setItem(key, "1");
          } catch {
            /* Still dismissed until navigation. */
          }
        }}
      >
        Dismiss setup
      </Button>
    </section>
  );
}

export function WorkspaceOverview() {
  return (
    <Workspace title="Overview" pollWorkspace>
      {(ctx) => {
        if (!ctx.data.answered && ctx.data.role === "member") {
          const ready =
            hasProvider(ctx.data) &&
            availableTokens(ctx.data.tokens).length > 0;
          return (
            <section className="setup setup-member">
              {ready ? (
                <>
                  <h2>This workspace is ready</h2>
                  <Link variant="primary" href="/playground">
                    Open Playground
                  </Link>
                </>
              ) : (
                <>
                  <h2>This workspace isn’t set up yet</h2>
                  <p>
                    Ask an owner or admin to connect a provider account and
                    create an API token.
                  </p>
                </>
              )}
            </section>
          );
        }
        return (
          <>
            {!ctx.data.answered && !hasProvider(ctx.data) && (
              <Checklist ctx={ctx} />
            )}
            <Report ctx={ctx} />
          </>
        );
      }}
    </Workspace>
  );
}
