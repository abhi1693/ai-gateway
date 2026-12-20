"use client";
import { visit } from "@/lib/navigation";
import { Button, Link, Input, Label } from "@/ui/atoms";

import { useEffect, useState } from "react";
import { ExternalLink, Link2, Plug } from "lucide-react";
import { type Context } from "./workspace";
import { DetailSection } from "@/ui/templates/detail";
import {
  AccountName,
  useAccountUpdate,
  ProviderPermissions,
  SavedConnectionCheck,
  VideoField,
} from "./provider-form";
import { groupHref } from "./provider-directory";
import { readFeatures } from "./features";
import { ApiError } from "@/lib/api/request";
import {
  useStartOpenRouter,
  useCancelOpenRouter,
  useCompleteOpenRouter,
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

type Attempt = Challenge & { name: string };
type Approval = { attempt: string; url: string };

function OpenRouterCodeForm({
  approval,
  name,
  options,
  busy,
  onClose,
}: Pick<Context, "options" | "busy"> & {
  approval: Approval;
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

  async function finish(code?: string) {
    const { attempt } = approval;
    setError("");
    try {
      if (code === undefined) {
        await cancel.mutateAsync({ data: { attempt } });
        onClose();
      } else {
        await complete.mutateAsync({ data: { attempt, code } });
        visit("/providers/connections/provider-" + encodeURIComponent(name));
      }
    } catch (e) {
      if (e instanceof ApiError) {
        if (e.status === 401) return location.replace("/");
        if (e.status === 422) {
          setError(
            "Paste only the one-time authorization code from OpenRouter.",
          );
          return;
        }
        if (code === undefined && e.status === 404) return onClose();
        onClose(e.message);
      } else {
        onClose(
          "Connection interrupted. Check your provider accounts before trying again.",
        );
      }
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
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (locked) return;
          const form = e.currentTarget;
          const code = String(new FormData(form).get("code")).trim();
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
      </form>
    </>
  );
}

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
  const brand = openrouter
    ? "OpenRouter"
    : google
      ? "Google"
      : grok
        ? "Grok"
        : "ChatGPT";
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
    ? "/providers/connections/" +
      (grok || google || openrouter ? "provider-" : "codex-") +
      reconnect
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

  function preferencesFor(form: HTMLFormElement): AccountDefaults {
    const fields = new FormData(form);
    return {
      revision: data.revision,
      flags: readFeatures(fields),
      video_generation: openrouter ? fields.has("video_generation") : undefined,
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
        else visit(url);
        return;
      }
      if (google) {
        const result = await gemini.mutateAsync({
          name: label,
          data: { project, preferences },
        });
        visit(result.url);
        return;
      }
      const challenge = await (grok ? xai : chatgpt).mutateAsync({
        name: label,
        data: preferences,
      });
      setPending({ ...challenge, name: label });
    } catch (e) {
      setError(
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
    async function check(attempt: string) {
      setChecking(true);
      try {
        const result = await poll({ attempt });
        if (stopped) return;
        if (result.status === "connected") {
          visit(
            "/providers/connections/" +
              (grok ? "provider-" : "codex-") +
              encodeURIComponent(pending!.name),
          );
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
  if (approval) {
    return (
      <OpenRouterCodeForm
        approval={approval}
        name={name}
        options={options}
        busy={busy}
        onClose={(message) => {
          setApproval(undefined);
          setError(message ?? "");
        }}
      />
    );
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
        <form
          className="provider-editor"
          onSubmit={(e) => {
            e.preventDefault();
            if (starting || busy) return;
            const preferences = preferencesFor(e.currentTarget);
            if (reconnect) {
              setError("");
              void update(reconnect, {
                name,
                subscription: provider === "openai",
                defaults: preferences.flags,
                video_generation: preferences.video_generation,
              });
              return;
            }
            void begin(name, preferences);
          }}
        >
          <div className="detail-layout">
            <DetailSection title="Connection" icon={Plug}>
              <p className="auth-info">
                {reconnect
                  ? "Changing the name or permissions keeps your current authorization."
                  : openrouter
                    ? "Approve a new API key on OpenRouter. Choose a credit limit and expiration there. Your OpenRouter balance pays for requests."
                    : google
                      ? "Use your Google Cloud project for Gemini API quota and billing."
                      : grok
                        ? "Connect an eligible Grok subscription. The approval screen may say Grok Build."
                        : "Use your ChatGPT subscription through Codex. No API key is needed."}
              </p>
              <div className="provider-fields">
                <AccountName
                  data={data}
                  name={name}
                  editing={reconnect}
                  onChange={setName}
                  disabled={busy || starting}
                />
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
                          void begin(reconnect, preferencesFor(form));
                      }}
                    >
                      <Link2 />
                      {starting ? "Starting…" : "Continue with " + brand}
                    </Button>
                    <small>
                      {renaming
                        ? "Save the new name before reauthorizing."
                        : google
                          ? "Use Continue with Google to change your Cloud project."
                          : "Use this to renew your authorization and apply these settings."}
                    </small>
                  </div>
                )}
              </div>
              <small className="auth-help">
                {" "}
                {openrouter
                  ? "Disconnecting removes the saved key here. Revoke unused keys on OpenRouter."
                  : google
                    ? "Enable the Generative Language API in this project. Google requests Cloud access."
                    : grok
                      ? "Approve the device code only on xAI’s site."
                      : "Enable device code authorization in ChatGPT security settings if prompted."}{" "}
                Your workspace’s personal tokens can use connected accounts.
              </small>
              {reconnect ? (
                <SavedConnectionCheck
                  ctx={{ options, busy }}
                  account={reconnect}
                  disabled={starting}
                />
              ) : (
                <p className="detail-more detail-note">
                  Authorize your account first. You can test the connection on
                  the account page.
                </p>
              )}
            </DetailSection>
            <ProviderPermissions
              account={reconnect}
              data={data}
              draft={draft?.flags}
              disabled={busy || starting}
            />
          </div>
          <div className="actions">
            <Link href={target} variant="secondary">
              Cancel
            </Link>
            {reconnect ? (
              <Button
                variant="primary"
                type="submit"
                disabled={busy || starting}
              >
                Save changes
              </Button>
            ) : (
              <Button
                type="submit"
                variant="primary"
                disabled={busy || starting}
              >
                <Link2 />
                {starting ? "Starting…" : "Continue with " + brand}
              </Button>
            )}
          </div>
        </form>
      )}
    </>
  );
}
