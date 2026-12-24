"use client";

import { Input } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import type { Context } from "@/components/workspace/context";

export function AccountName({
  data,
  name,
  editing,
  onChange,
  disabled,
}: Readonly<{
  data: Context["data"];
  name: string;
  editing?: string;
  onChange: (value: string) => void;
  disabled: boolean;
}>) {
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
          ? "Update any clients that use the old name directly."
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
