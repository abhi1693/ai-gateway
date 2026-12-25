import { useLayoutEffect, useRef } from "react";
import type { SignedInAccount } from "@/lib/api/generated";
import { Button, Form, Input } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import type { useBrowserActions } from "./browser-session";
import { Identity } from "./identity";

export function AccountLabelForm({
  account,
  actions,
  cancel,
  saved,
}: Readonly<{
  account: SignedInAccount;
  actions: ReturnType<typeof useBrowserActions>;
  cancel: () => void;
  saved: (label: string) => void;
}>) {
  const input = useRef<HTMLInputElement>(null);
  useLayoutEffect(() => {
    if (actions.error) input.current?.focus();
  }, [actions.error]);

  return (
    <Form
      className="account-label-form"
      onSubmit={(values) => {
        const label = values.get("label");
        if (typeof label !== "string") return;
        void actions.label(account.id, label, () => saved(label));
      }}
    >
      <div className="account-label-identity">
        <Identity account={account} />
      </div>
      <Field
        label="Account label"
        hint={account.label ? "Leave blank to reset." : undefined}
        error={
          actions.invalid
            ? "Use up to 50 characters on one line. Remove any hidden characters."
            : actions.error
        }
      >
        {(field) => (
          <Input
            {...field}
            ref={input}
            name="label"
            maxLength={50}
            readOnly={actions.busy}
            autoFocus
            defaultValue={account.label ?? ""}
            placeholder="e.g. Personal or Work"
            autoComplete="off"
            onChange={actions.error ? actions.clearError : undefined}
          />
        )}
      </Field>
      <div className="actions">
        <Button disabled={actions.busy} onClick={cancel}>
          Cancel
        </Button>
        <Button
          type="submit"
          variant="primary"
          disabled={actions.busy}
          aria-busy={actions.busy}
        >
          {actions.busy ? "Saving…" : "Save label"}
        </Button>
      </div>
    </Form>
  );
}
