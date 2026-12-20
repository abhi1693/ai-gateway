"use client";

import { useState, useRef } from "react";
import { CheckCircle2, CircleAlert, Plug, ShieldCheck } from "lucide-react";
import {
  useCreateProvider,
  useUpdateConnection,
  type ConnectionUpdate,
  type FeatureFlags,
  useTestConnection,
  type ProviderChoice,
  type ProviderCredentials,
  type ConnectionReport,
} from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { visit, replacePage } from "@/lib/navigation";
import { Button, Input, Label, Link } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { DetailSection } from "@/ui/templates/detail";
import { FeatureFields, readFeatures } from "./features";
import type { Context } from "./workspace";
import { groupHref } from "./provider-directory";

// A draft may contain a credential. Never queue it offline or retain it for retry.
const mutation = { gcTime: 0, retry: false, networkMode: "always" } as const;

export function AccountName({
  data,
  name,
  editing,
  onChange,
  disabled,
}: {
  data: Context["data"];
  name: string;
  editing?: string;
  onChange: (value: string) => void;
  disabled: boolean;
}) {
  const taken =
    name !== editing &&
    (Object.hasOwn(data.providers, name) ||
      data.subscriptions.includes(name) ||
      data.managed_accounts.includes(name));
  const error =
    name === "codex"
      ? "The name codex is reserved. Choose another name."
      : taken
        ? "This account name is already in use in this workspace."
        : undefined;
  return (
    <Field
      className="wide"
      label="Account name"
      error={error}
      hint={
        editing && name && editing !== name
          ? "Pools, routes and token grants will update automatically. Update any clients that use the old name directly."
          : undefined
      }
    >
      {(props) => (
        <Input
          {...props}
          ref={(input) => input?.setCustomValidity(error ?? "")}
          required
          name="name"
          value={name}
          onChange={(e) => onChange(e.target.value)}
          maxLength={48}
          pattern="[a-zA-Z0-9_\-]+"
          title="Use letters, numbers, underscores or hyphens."
          autoComplete="off"
          spellCheck={false}
          disabled={disabled}
        />
      )}
    </Field>
  );
}

export function useAccountUpdate(
  ctx: Pick<Context, "options" | "run" | "data">,
) {
  const update = useUpdateConnection({ request: ctx.options, mutation });
  return (current: string, changes: Omit<ConnectionUpdate, "revision">) =>
    ctx.run(async () => {
      try {
        await update.mutateAsync({
          name: current,
          data: { ...changes, revision: ctx.data.revision },
        });
      } finally {
        update.reset();
      }
      const destination =
        "/providers/connections/" +
        (changes.subscription ? "codex-" : "provider-") +
        changes.name;
      if (changes.name === current) visit(destination);
      else replacePage(destination);
    }, "Provider account updated.");
}

function useConnectionCheck(ctx: Pick<Context, "options">, account?: string) {
  const test = useTestConnection({ request: ctx.options, mutation });
  const [result, show] = useState<ConnectionReport | string>();
  async function check(settings?: ProviderCredentials) {
    show(undefined);
    try {
      show(await test.mutateAsync({ data: { account, settings } }));
    } catch (e) {
      show(
        e instanceof ApiError
          ? e.message
          : "Could not reach AI Gateway. Try again.",
      );
    } finally {
      test.reset();
    }
  }
  return {
    check,
    result,
    pending: test.isPending,
    clear: () => show(undefined),
  };
}

function ConnectionCheck({
  state,
  disabled,
  onCheck,
}: {
  state: ReturnType<typeof useConnectionCheck>;
  disabled: boolean;
  onCheck: () => void;
}) {
  const { result, pending } = state;
  return (
    <div className="connection-check">
      <Button type="button" onClick={onCheck} disabled={disabled || pending}>
        <Plug />
        {pending ? "Testing…" : "Test connection"}
      </Button>
      {typeof result === "string" ? (
        <div role="alert">
          <CircleAlert />
          {result}
        </div>
      ) : (
        <div role="status" data-verified={!!result}>
          {result ? (
            <>
              <CheckCircle2 />
              Connected ·{" "}
              {result.models === 0
                ? "No models returned"
                : result.models.toLocaleString() +
                  (result.models === 1 ? " model" : " models")}{" "}
              · {result.duration_ms.toLocaleString()} ms
            </>
          ) : pending ? (
            "Requesting models…"
          ) : (
            "Lists models without saving or sending a prompt."
          )}
        </div>
      )}
    </div>
  );
}

export function SavedConnectionCheck({
  ctx,
  account,
  disabled = false,
}: {
  ctx: Pick<Context, "options" | "busy">;
  account: string;
  disabled?: boolean;
}) {
  const state = useConnectionCheck(ctx, account);
  return (
    <ConnectionCheck
      state={state}
      disabled={ctx.busy || disabled}
      onCheck={() => void state.check()}
    />
  );
}

export function ProviderPermissions({
  data,
  account,
  draft,
  disabled,
}: {
  data: Context["data"];
  account?: string;
  draft?: FeatureFlags;
  disabled: boolean;
}) {
  return (
    <DetailSection title="Default permissions" icon={ShieldCheck}>
      <p className="detail-note">
        Applies to supported models unless overridden per model.
      </p>
      <div className="provider-permissions">
        <FeatureFields
          compact
          flags={
            draft ?? (account ? data.features[account]?.defaults : undefined)
          }
          base={(k) => data.feature_defaults[k] ?? false}
          busy={disabled}
        />
      </div>
    </DetailSection>
  );
}

export function VideoField({
  provider,
  current,
  disabled,
}: {
  provider: string;
  current?: boolean | null;
  disabled: boolean;
}) {
  return (
    <div className="wide provider-video">
      <Label className="check">
        <Input
          type="checkbox"
          defaultChecked={current ?? true}
          name="video_generation"
          disabled={disabled}
        />
        {provider === "openai"
          ? "Enable OpenAI-hosted video"
          : "Enable text-to-video models"}
      </Label>
      <small>
        {provider === "openai"
          ? "OpenAI bills for the model and hosted container on video requests."
          : "OpenRouter charges apply. Video models require video output and cannot use token budgets."}
      </small>
    </div>
  );
}

export function ProviderForm({
  ctx,
  provider,
  editing,
  suggestion,
}: {
  ctx: Context;
  provider: ProviderChoice;
  editing?: string;
  suggestion: string;
}) {
  const { data, run, busy, options } = ctx;
  const current = editing ? data.providers[editing] : undefined;
  const create = useCreateProvider({ request: options, mutation });
  const update = useAccountUpdate(ctx);
  const [name, setName] = useState(editing ?? suggestion);
  const test = useConnectionCheck(ctx, editing);
  const disabled = busy || test.pending;
  const formRef = useRef<HTMLFormElement>(null);
  const [endpoint, setEndpoint] = useState(
    current?.base_url ?? provider.base_url ?? "",
  );
  const [removeKey, setRemoveKey] = useState(false);
  const changed =
    !!current &&
    endpoint.trim().replace(/\/+$/, "") !==
      current.base_url.replace(/\/+$/, "");
  const acceptsKey = provider.methods.includes("api_key");
  const keyless = provider.methods.includes("keyless");
  const retained = !!current?.has_key && !removeKey;
  const requireKey = retained ? changed : !keyless;
  const permissions = provider.id !== "typesafe";
  const video = current
    ? current.video_generation != null
    : ["openai", "openrouter"].includes(provider.id);
  const target = editing
    ? "/providers/connections/provider-" + editing
    : groupHref(provider.id);

  function credentials(fields: FormData): ProviderCredentials {
    const key = String(fields.get("key") ?? "").trim();
    return {
      provider_id: provider.id,
      base_url: provider.local ? endpoint.trim() : undefined,
      method: key || retained || !keyless ? "api_key" : "keyless",
      api_key: key || undefined,
      concurrency: Number(fields.get("limit")),
    };
  }
  return (
    <form
      ref={formRef}
      className="provider-editor"
      onChange={test.clear}
      onSubmit={(e) => {
        e.preventDefault();
        if (disabled) return;
        const form = e.currentTarget;
        const fields = new FormData(form);
        const settings = credentials(fields);
        const preferences = {
          defaults: permissions ? readFeatures(fields) : undefined,
          video_generation: video ? fields.has("video_generation") : undefined,
        };
        if (editing) {
          void update(editing, {
            name,
            subscription: false,
            settings,
            ...preferences,
          });
          return;
        }
        void run(async () => {
          try {
            await create.mutateAsync({
              name,
              data: { ...settings, ...preferences, revision: data.revision },
            });
          } finally {
            create.reset();
          }
          form.reset();
          visit("/providers/connections/provider-" + name);
        }, "Provider connected.");
      }}
    >
      <div className={permissions ? "detail-layout" : "detail-stack"}>
        <DetailSection title="Connection" icon={Plug}>
          <div className="provider-fields">
            <AccountName
              data={data}
              name={name}
              editing={editing}
              onChange={setName}
              disabled={disabled}
            />
            <Field
              className="wide"
              label="API base URL"
              hint={
                provider.local
                  ? "Use the API root, including /v1 if required. Private hosts must be approved."
                  : "Set by the provider catalog."
              }
            >
              {(props) => (
                <Input
                  {...props}
                  type="url"
                  required={!!provider.local}
                  readOnly={!provider.local}
                  name="base_url"
                  value={endpoint}
                  onChange={
                    provider.local
                      ? (e) => setEndpoint(e.target.value)
                      : undefined
                  }
                  autoComplete="off"
                  spellCheck={false}
                  maxLength={2048}
                  disabled={disabled}
                  placeholder={
                    provider.base_url || "https://inference.example.com/v1"
                  }
                />
              )}
            </Field>
            {acceptsKey && (
              <Field
                className="wide"
                label={"API key" + (keyless ? " (optional)" : "")}
                hint={
                  removeKey
                    ? "Saving will remove the stored key and use this endpoint without authentication."
                    : retained && changed
                      ? "Enter a new key for this URL. Saved keys cannot be sent to a different endpoint."
                      : keyless
                        ? retained
                          ? "Leave blank to keep your saved key."
                          : "Leave blank for keyless access. Keys require HTTPS."
                        : undefined
                }
              >
                {(props) => (
                  <Input
                    {...props}
                    key={endpoint + String(removeKey)}
                    type="password"
                    name="key"
                    disabled={removeKey || disabled}
                    required={requireKey}
                    pattern="[!-~]+"
                    title="Enter an API key without spaces."
                    autoComplete="new-password"
                    placeholder={
                      retained && !changed
                        ? "Leave blank to keep your key"
                        : "Paste your API key"
                    }
                  />
                )}
              </Field>
            )}
            {keyless && current?.has_key && (
              <Label className="check wide">
                <Input
                  type="checkbox"
                  checked={removeKey}
                  disabled={disabled}
                  onChange={(e) => setRemoveKey(e.target.checked)}
                />
                Remove saved API key
              </Label>
            )}
            <Field className="wide provider-limit" label="Concurrent requests">
              {(props) => (
                <Input
                  {...props}
                  type="number"
                  name="limit"
                  min={1}
                  max={256}
                  required
                  defaultValue={current?.concurrency ?? 8}
                  disabled={disabled}
                />
              )}
            </Field>
            {video && (
              <VideoField
                provider={provider.id}
                current={current?.video_generation}
                disabled={disabled}
              />
            )}
          </div>
          <ConnectionCheck
            state={test}
            disabled={busy}
            onCheck={() => {
              const form = formRef.current;
              if (form?.reportValidity())
                void test.check(credentials(new FormData(form)));
            }}
          />
        </DetailSection>
        {permissions && (
          <ProviderPermissions
            data={data}
            account={editing}
            disabled={disabled}
          />
        )}
      </div>
      <div className="actions">
        <Link href={target} variant="secondary">
          Cancel
        </Link>
        <Button type="submit" variant="primary" disabled={disabled}>
          {editing ? "Save changes" : "Connect " + provider.name}
        </Button>
      </div>
    </form>
  );
}
