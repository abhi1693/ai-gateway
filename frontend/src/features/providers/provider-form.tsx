"use client";

import { inSetup, connectionDestination } from "../workspace/setup-path";
import { fieldText } from "@/lib/field-value";
import { withoutTrailingSlashes } from "./endpoint";
import {
  CircuitSettings,
  readCircuit,
} from "@/features/providers/circuit-settings";
import { useState, useRef } from "react";

import {
  useCreateProvider,
  type ProviderChoice,
  type ProviderCredentials,
} from "@/lib/api/generated";
import { visit } from "@/lib/navigation";
import { Form, Button, Input, Link } from "@/ui/atoms";
import { Checkbox, Field } from "@/ui/molecules/fields";
import { ConnectionFields } from "./connection-fields";
import { readFeatures } from "@/features/features/flags";
import type { Context } from "@/features/workspace/context";
import { groupHref } from "./directory";
import {
  mutation,
  useAccountUpdate,
  useConnectionCheck,
} from "./account-update";
import { AccountName } from "./account-name";
import { ConnectionCheck } from "./connection-check";
import { ProviderPermissions } from "./provider-permissions";
import { VideoField } from "./video-field";

export function ProviderForm({
  ctx,
  provider,
  editing,
  suggestion,
}: Readonly<{
  ctx: Context;
  provider: ProviderChoice;
  editing?: string;
  suggestion: string;
}>) {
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
    withoutTrailingSlashes(endpoint.trim()) !==
      withoutTrailingSlashes(current.base_url);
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
    const key = fieldText(fields.get("key")).trim();
    return {
      provider_id: provider.id,
      base_url: provider.local ? endpoint.trim() : undefined,
      method: key || retained || !keyless ? "api_key" : "keyless",
      api_key: key || undefined,
      concurrency: fields.has("limit")
        ? Number(fields.get("limit"))
        : undefined,
    };
  }
  function credentialHint() {
    if (removeKey)
      return "Saving will remove the stored key and use this endpoint without authentication.";
    if (retained && changed)
      return "Enter a new key for this URL. Saved keys cannot be sent to a different endpoint.";
    if (keyless)
      return retained
        ? "Leave blank to keep your saved key."
        : "Leave blank for keyless access. Keys require HTTPS.";
    return undefined;
  }
  return (
    <Form
      ref={formRef}
      className="provider-editor"
      onChange={test.clear}
      onSubmit={(fields, form) => {
        if (disabled) return;

        const settings = credentials(fields);
        const preferences = {
          circuit_breaker: readCircuit(fields),
          defaults: permissions ? readFeatures(fields) : undefined,
          video_generation:
            video && !inSetup() ? fields.has("video_generation") : undefined,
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
          visit(
            connectionDestination("/providers/connections/provider-" + name),
          );
        }, "Provider connected.");
      }}
    >
      <ConnectionFields
        name={
          <AccountName
            data={data}
            name={name}
            editing={editing}
            onChange={setName}
            disabled={disabled}
          />
        }
        local={provider.local}
        endpoint={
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
        }
        credentials={
          <>
            {acceptsKey && (
              <Field
                className="wide"
                label={"API key" + (keyless ? " (optional)" : "")}
                hint={credentialHint()}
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
              <Checkbox
                className="wide"
                checked={removeKey}
                disabled={disabled}
                onChange={(e) => setRemoveKey(e.target.checked)}
              >
                Remove saved API key
              </Checkbox>
            )}
          </>
        }
        options={
          <>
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
          </>
        }
        check={
          <ConnectionCheck
            state={test}
            disabled={busy}
            onCheck={() => {
              const form = formRef.current;
              if (form?.reportValidity())
                void test.check(credentials(new FormData(form)));
            }}
          />
        }
        permissions={
          permissions && (
            <ProviderPermissions
              data={data}
              account={editing}
              disabled={disabled}
            />
          )
        }
        circuit={
          <CircuitSettings
            current={
              editing ? data.features[editing]?.circuit_breaker : undefined
            }
            disabled={disabled}
          />
        }
      />
      <div className="actions">
        {!inSetup() && (
          <Link href={target} variant="secondary">
            Cancel
          </Link>
        )}
        <Button type="submit" variant="primary" disabled={disabled}>
          {editing ? "Save changes" : "Connect " + provider.name}
        </Button>
      </div>
    </Form>
  );
}
