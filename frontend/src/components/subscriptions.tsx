"use client";
import { Button, Link, Input, Label } from "@/ui/atoms";

import { useEffect, useState } from "react";
import { ExternalLink, Link2 } from "lucide-react";
import { type Context } from "./workspace";
import { ApiError } from "@/lib/api/request";
import {
  useStartOpenRouter,
  useStartGemini,
  useStartGrok,
  useCheckGrok,
  useCancelGrok,
  useStartSubscription,
  useCheckSubscription,
  useCancelSubscription,
  type Challenge,
} from "@/lib/api/generated";

type Attempt = Challenge & { name: string };

export function SubscriptionForm({
  provider,
  data,
  options,
  busy,
  reconnect,
  initialName,
  onLock,
}: Context & {
  provider: string;
  reconnect?: string;
  initialName: string;
  onLock: (locked: boolean) => void;
}) {
  const grok = provider === "xai";
  const google = provider === "gemini";
  const openrouter = provider === "openrouter";
  const brand = openrouter
    ? "OpenRouter"
    : google
      ? "Google"
      : grok
        ? "Grok"
        : "ChatGPT";
  const [project, setProject] = useState("");
  const [pending, setPending] = useState<Attempt>();
  const [error, setError] = useState("");
  const [starting, setStarting] = useState(false);
  const [name, setName] = useState(reconnect ?? initialName);
  useEffect(() => {
    onLock(starting || !!pending);
  }, [starting, pending, onLock]);
  const [retry, setRetry] = useState(0);
  const [paused, setPaused] = useState(false);
  const [checking, setChecking] = useState(false);
  const auth = { request: options };
  const router = useStartOpenRouter(auth);
  const gemini = useStartGemini(auth);
  const xai = useStartGrok(auth);
  const chatgpt = useStartSubscription(auth);
  const pollXai = useCheckGrok(auth).mutateAsync;
  const pollOpenAI = useCheckSubscription(auth).mutateAsync;
  const poll = grok ? pollXai : pollOpenAI;
  const cancelGrok = useCancelGrok(auth);
  const cancelSubscription = useCancelSubscription(auth);

  async function begin(label: string) {
    setStarting(true);
    setError("");
    setPaused(false);
    try {
      if (openrouter) {
        const result = await router.mutateAsync({ name: label });
        location.assign(result.url);
        return;
      }
      if (google) {
        const result = await gemini.mutateAsync({
          name: label,
          data: { project },
        });
        location.assign(result.url);
        return;
      }
      const challenge = await (grok ? xai : chatgpt).mutateAsync({
        name: label,
      });
      setPending({ ...challenge, name: label });
    } catch (e) {
      setError(
        e instanceof ApiError
          ? e.message
          : "Could not reach the router. Try again.",
      );
    } finally {
      setStarting(false);
    }
  }

  useEffect(() => {
    if (!pending || paused) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function check(attempt: string) {
      setChecking(true);
      try {
        const result = await poll({ attempt });
        if (stopped) return;
        if (result.status === "connected") {
          location.assign("/models");
          return;
        }
        timer = setTimeout(() => check(attempt), 3000);
      } catch (e) {
        if (stopped) return;
        if (e instanceof ApiError && e.status === 401) {
          location.replace("/");
          return;
        }
        setError(
          e instanceof ApiError
            ? e.message
            : "Connection interrupted. Try checking again.",
        );
        if (e instanceof ApiError && [400, 404, 409].includes(e.status))
          setPending(undefined);
        else setPaused(true);
      } finally {
        if (!stopped) setChecking(false);
      }
    }
    timer = setTimeout(() => check(pending.attempt), 2500);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [pending, poll, retry, paused]);

  async function cancel() {
    if (!pending) return;
    setPaused(true);
    setStarting(true);
    try {
      await (grok ? cancelGrok : cancelSubscription).mutateAsync({
        attempt: pending.attempt,
      });
      setPending(undefined);
      setError("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        location.reload();
        return;
      }
      setError("Could not cancel. Try again.");
    } finally {
      setStarting(false);
    }
  }
  return (
    <>
      <p role="alert">{error}</p>
      {pending ? (
        <div className="device">
          <strong>Connect {pending.name}</strong>
          <p>
            Sign in to {brand} in a new tab and enter this one-time code. Keep
            this page open.
          </p>
          <code>{pending.code}</code>
          <small>
            Never share this code. {!grok && "It expires in 15 minutes."}
          </small>
          <div className="actions">
            <Button disabled={starting || checking} onClick={cancel}>
              Cancel
            </Button>
            {paused ? (
              <Button
                disabled={starting}
                onClick={() => {
                  setPaused(false);
                  setError("");
                  setRetry(retry + 1);
                }}
              >
                Check again
              </Button>
            ) : null}
            <Link
              variant="primary"
              href={pending.verification_url}
              target="_blank"
              rel="noopener noreferrer"
            >
              Open {grok ? "xAI" : "OpenAI"} <ExternalLink />
            </Link>
          </div>
          {!paused && <small role="status">Waiting for authorization…</small>}
        </div>
      ) : (
        <>
          <p>
            {openrouter
              ? "Approve a new API key on OpenRouter. Choose a credit limit and expiration there. Your OpenRouter balance pays for requests."
              : google
                ? "Use your Google Cloud project for Gemini API quota and billing."
                : grok
                  ? "Connect an eligible Grok subscription. The approval screen may say Grok Build."
                  : "Use your ChatGPT subscription through Codex. No API key is needed."}
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (
                (!reconnect &&
                  (data.subscriptions.includes(name) ||
                    Object.hasOwn(data.providers, name))) ||
                data.managed_accounts.includes(name)
              ) {
                setError(
                  "Choose another name or reconnect the existing account.",
                );
                return;
              }
              void begin(name);
            }}
          >
            <Label>
              Account name
              <Input
                readOnly={!!reconnect}
                required
                maxLength={48}
                pattern="[a-zA-Z0-9_\-]+"
                placeholder="e.g. personal"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </Label>
            {google && (
              <Label>
                Google Cloud project ID
                <Input
                  required
                  value={project}
                  onChange={(e) => setProject(e.target.value)}
                  pattern="[a-z][a-z0-9\-]{4,28}[a-z0-9]"
                  placeholder="my-cloud-project"
                />
              </Label>
            )}
            <Button variant="primary" disabled={busy || starting}>
              <Link2 />
              {starting ? "Starting…" : "Continue with " + brand}
            </Button>
            <small className="wide">
              {openrouter
                ? "Disconnecting removes the saved key here. Revoke unused keys on OpenRouter."
                : google
                  ? "Enable the Generative Language API in this project. Google requests Cloud access."
                  : grok
                    ? "Approve the device code only on xAI’s site."
                    : "Enable device code authorization in ChatGPT security settings if prompted."}{" "}
              Your workspace’s personal tokens can use connected accounts.
            </small>
          </form>
        </>
      )}
    </>
  );
}
