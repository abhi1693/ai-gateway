"use client";

import {
  inSetup,
  setupAuthorization,
  connectionDestination,
} from "../workspace/setup-path";
import { confirmed, notifyError } from "@/ui/feedback";
import {
  CircuitSettings,
  readCircuit,
} from "@/features/providers/circuit-settings";
import { visit } from "@/lib/navigation";
import { Form, Button, Icon, Link, Input, Label } from "@/ui/atoms";
import { useEffect, useState } from "react";
import { ExternalLink, Link2 } from "lucide-react";
import type { Context } from "@/features/workspace/context";
import { ConnectionFields } from "./connection-fields";
import { AccountName } from "./account-name";
import { useAccountUpdate } from "./account-update";
import { ProviderPermissions } from "./provider-permissions";
import { SavedConnectionCheck } from "./saved-connection-check";
import { VideoField } from "./video-field";
import { groupHref } from "./directory";
import { readFeatures } from "@/features/features/flags";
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
  type AccountDefaults,
} from "@/lib/api/generated";
import {
  type Approval,
  signInDetails,
  reconnectHint,
  pollFailure,
} from "./subscriptions";
import { OpenRouterCodeForm } from "./open-router-code-form";

type Attempt = Challenge & { name: string };

export function SubscriptionForm({
  provider,
  data,
  options,
  busy,
  run,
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
  const { brand, authorization, setup, prefix } = signInDetails(provider);
  const [project, setProject] = useState("");
  const [pending, setPending] = useState<Attempt>();
  const [approval, setApproval] = useState<Approval>();
  const [error, setError] = useState("");
  const [starting, setStarting] = useState(false);
  const [name, setName] = useState(reconnect ?? initialName);
  useEffect(() => {
    onLock(starting || !!pending || !!approval);
  }, [starting, pending, approval, onLock]);
  const [retry, setRetry] = useState(0);
  const [paused, setPaused] = useState(false);
  const [checking, setChecking] = useState(false);
  const auth = { request: options };
  const update = useAccountUpdate({ options, data, run });
  const [draft, setDraft] = useState<AccountDefaults>();
  const renaming = !!reconnect && reconnect !== name;
  const target = reconnect
    ? "/providers/connections/" + prefix + reconnect
    : groupHref(provider);
  const router = useStartOpenRouter({ ...auth, mutation: { gcTime: 0 } });
  const gemini = useStartGemini(auth);
  const xai = useStartGrok(auth);
  const chatgpt = useStartSubscription(auth);
  const pollXai = useCheckGrok(auth).mutateAsync;
  const pollOpenAI = useCheckSubscription(auth).mutateAsync;
  const poll = grok ? pollXai : pollOpenAI;
  const cancelGrok = useCancelGrok(auth);
  const cancelSubscription = useCancelSubscription(auth);

  function preferencesFor(fields: FormData): AccountDefaults {
    return {
      revision: data.revision,
      circuit_breaker: readCircuit(fields),
      flags: readFeatures(fields),
      video_generation:
        openrouter && !inSetup() ? fields.has("video_generation") : undefined,
    };
  }

  async function begin(label: string, preferences: AccountDefaults) {
    if (renaming) return;
    if (google && !project) {
      setError("Enter the Google Cloud project ID to reauthorize.");
      return;
    }
    setDraft(preferences);
    setStarting(true);
    setError("");
    setPaused(false);
    try {
      if (openrouter) {
        const { attempt, url } = await router.mutateAsync({
          name: label,
          data: preferences,
        });
        router.reset();
        if (attempt) setApproval({ attempt, url });
        else {
          setupAuthorization(true);
          visit(url);
        }
        return;
      }
      if (google) {
        const result = await gemini.mutateAsync({
          name: label,
          data: { project, preferences },
        });
        setupAuthorization(true);
        visit(result.url);
        return;
      }
      const challenge = await (grok ? xai : chatgpt).mutateAsync({
        name: label,
        data: preferences,
      });
      setPending({ ...challenge, name: label });
    } catch (e) {
      notifyError(
        e instanceof ApiError
          ? e.message
          : "Could not reach AI Gateway. Try again.",
      );
    } finally {
      setStarting(false);
    }
  }

  useEffect(() => {
    if (!pending || paused) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const { attempt, name: accountName } = pending;
    function handleFailure(error: unknown) {
      const problem = error instanceof ApiError ? error : undefined;
      const action = pollFailure(problem?.status);
      if (action === "sign-in") {
        location.replace("/");
        return;
      }
      notifyError(
        problem?.message ?? "Connection interrupted. Try checking again.",
      );
      if (action === "restart") setPending(undefined);
      else setPaused(true);
    }
    async function check() {
      setChecking(true);
      try {
        const result = await poll({ attempt });
        if (stopped) return;
        if (result.status !== "connected") {
          timer = setTimeout(check, 3000);
          return;
        }
        visit(
          connectionDestination(
            "/providers/connections/" +
              prefix +
              encodeURIComponent(accountName),
          ),
        );
        confirmed(reconnect ? "Provider reconnected." : "Provider connected.");
      } catch (e) {
        if (!stopped) handleFailure(e);
      } finally {
        if (!stopped) setChecking(false);
      }
    }
    timer = setTimeout(check, 2500);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [pending, poll, retry, paused, reconnect, prefix]);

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
      notifyError("Could not cancel. Try again.");
    } finally {
      setStarting(false);
    }
  }
  if (approval) {
    return (
      <OpenRouterCodeForm
        reconnect={!!reconnect}
        approval={approval}
        name={name}
        options={options}
        busy={busy}
        onClose={(message) => {
          setApproval(undefined);
          if (message) notifyError(message);
        }}
      />
    );
  }
  function submitLabel() {
    if (reconnect) return "Save changes";
    return starting ? "Starting…" : "Continue with " + brand;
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
          {!paused && (
            <output className="status-small">Waiting for authorization…</output>
          )}
        </div>
      ) : (
        <Form
          className="provider-editor"
          onSubmit={(values) => {
            if (starting || busy) return;
            const preferences = preferencesFor(values);
            if (reconnect) {
              setError("");
              void update(reconnect, {
                name,
                subscription: provider === "openai",
                defaults: preferences.flags,
                circuit_breaker: preferences.circuit_breaker,
                video_generation: preferences.video_generation,
              });
              return;
            }
            void begin(name, preferences);
          }}
        >
          <ConnectionFields
            name={
              <AccountName
                data={data}
                name={name}
                editing={reconnect}
                onChange={setName}
                disabled={busy || starting}
              />
            }
            help={!reconnect && <p className="auth-info">{authorization}</p>}
            credentials={
              <>
                {google && (
                  <Label className="wide">
                    Google Cloud project ID
                    <Input
                      required={!reconnect}
                      disabled={busy || starting || renaming}
                      value={project}
                      onChange={(e) => setProject(e.target.value)}
                      pattern="[a-z][a-z0-9\-]{4,28}[a-z0-9]"
                      placeholder="my-cloud-project"
                    />
                  </Label>
                )}
              </>
            }
            options={
              <>
                {openrouter && (
                  <VideoField
                    provider={provider}
                    current={
                      draft?.video_generation ??
                      (reconnect
                        ? data.providers[reconnect]?.video_generation
                        : undefined)
                    }
                    disabled={busy || starting}
                  />
                )}
                {reconnect && (
                  <div className="wide auth-choice">
                    <Button
                      type="button"
                      disabled={busy || starting || renaming}
                      onClick={(event) => {
                        const form = event.currentTarget.form;
                        if (form?.reportValidity())
                          void begin(
                            reconnect,
                            preferencesFor(new FormData(form)),
                          );
                      }}
                    >
                      <Link2 />
                      {starting ? "Starting…" : "Continue with " + brand}
                    </Button>
                    <small>{reconnectHint(renaming, google)}</small>
                  </div>
                )}
              </>
            }
            check={
              <>
                <small className="auth-help">
                  {" "}
                  {setup} Your workspace’s personal tokens can use connected
                  accounts.
                </small>
                {reconnect && (
                  <SavedConnectionCheck
                    ctx={{ options, busy }}
                    account={reconnect}
                    disabled={starting}
                  />
                )}
              </>
            }
            permissions={
              <ProviderPermissions
                account={reconnect}
                data={data}
                draft={draft?.flags}
                disabled={busy || starting}
              />
            }
            circuit={
              <CircuitSettings
                current={
                  draft?.circuit_breaker ??
                  (reconnect
                    ? data.features[reconnect]?.circuit_breaker
                    : undefined)
                }
                disabled={busy || starting}
              />
            }
          />
          <div className="actions">
            {!inSetup() && (
              <Link href={target} variant="secondary">
                Cancel
              </Link>
            )}
            <Button type="submit" variant="primary" disabled={busy || starting}>
              {!reconnect && <Icon icon={Link2} />}
              {submitLabel()}
            </Button>
          </div>
        </Form>
      )}
    </>
  );
}
