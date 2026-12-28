"use client";

import { connectionDestination } from "../workspace/setup-path";
import { fieldText } from "@/lib/field-value";
import { confirmed } from "@/ui/feedback";
import { visit } from "@/lib/navigation";
import { Form, Button, Link, Input, Label } from "@/ui/atoms";
import { useState } from "react";
import { ExternalLink } from "lucide-react";
import type { Context } from "@/features/workspace/context";
import { ApiError } from "@/lib/api/request";
import {
  useCancelOpenRouter,
  useCompleteOpenRouter,
} from "@/lib/api/generated";
import type { Approval } from "./subscriptions";

export function OpenRouterCodeForm({
  approval,
  reconnect,
  name,
  options,
  busy,
  onClose,
}: Pick<Context, "options" | "busy"> & {
  approval: Approval;
  reconnect: boolean;
  name: string;
  onClose: (message?: string) => void;
}) {
  const [error, setError] = useState("");
  const complete = useCompleteOpenRouter({
    request: options,
    mutation: { gcTime: 0, retry: false, networkMode: "always" },
  });
  const cancel = useCancelOpenRouter({ request: options });
  const locked = busy || complete.isPending || cancel.isPending;

  function handleFailure(error: unknown, cancelling: boolean) {
    if (!(error instanceof ApiError)) {
      onClose(
        "Connection interrupted. Check your provider accounts before trying again.",
      );
      return;
    }
    if (error.status === 401) return location.replace("/");
    if (error.status === 422) {
      setError("Paste only the one-time authorization code from OpenRouter.");
      return;
    }
    if (cancelling && error.status === 404) return onClose();
    onClose(error.message);
  }

  async function finish(code?: string) {
    const { attempt } = approval;
    setError("");
    try {
      if (code === undefined) {
        await cancel.mutateAsync({ data: { attempt } });
        onClose();
      } else {
        await complete.mutateAsync({ data: { attempt, code } });
        visit(
          connectionDestination(
            "/providers/connections/provider-" + encodeURIComponent(name),
          ),
        );
        confirmed(reconnect ? "Provider reconnected." : "Provider connected.");
      }
    } catch (e) {
      handleFailure(e, code === undefined);
    } finally {
      complete.reset();
    }
  }

  return (
    <>
      <p>
        Approve a key for <strong>{name}</strong> in a new tab, then paste the
        one-time code here within 10 minutes.
      </p>
      <p>
        <Link href={approval.url} target="_blank" rel="noopener noreferrer">
          Authorize on OpenRouter <ExternalLink />
        </Link>
      </p>
      <p role="alert">{error}</p>
      <Form
        onSubmit={(fields, form) => {
          if (locked) return;

          const code = fieldText(fields.get("code")).trim();
          form.reset();
          void finish(code);
        }}
      >
        <Label className="wide">
          Authorization code
          <Input
            name="code"
            type="password"
            autoComplete="one-time-code"
            required
            maxLength={1024}
            disabled={locked}
            placeholder="Paste the code from OpenRouter"
          />
        </Label>
        <small className="wide">
          This page uses HTTP. Only continue on a trusted network.
        </small>
        <div className="actions wide">
          <Button type="button" disabled={locked} onClick={() => void finish()}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={locked}>
            {complete.isPending ? "Connecting…" : "Connect account"}
          </Button>
        </div>
      </Form>
    </>
  );
}
