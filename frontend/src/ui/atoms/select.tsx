"use client";

import { useLayoutEffect, useRef, useState, type ComponentProps } from "react";
import { type Choice, Combobox } from "./combobox";

// Keep the browser's option selection, FormData and change events for forms
// with optgroups, dynamic options, reset buttons and uncontrolled defaults.
// Only the editable combobox is visible, labelled or focusable.
export function Select({
  id,
  className,
  title,
  name,
  required,
  disabled,
  "aria-label": label,
  "aria-describedby": describedBy,
  "aria-invalid": invalid,
  "aria-labelledby": labelledBy,
  ...props
}: ComponentProps<"select">) {
  const native = useRef<HTMLSelectElement>(null);
  const [snapshot, setSnapshot] = useState<{
    value: string;
    choices: Choice[];
  }>({ value: "", choices: [] });
  useLayoutEffect(() => {
    const field = native.current!;
    function read() {
      const choices = Array.from(field.options)
        .filter((o) => !o.hidden)
        .map((o) => {
          const parent = o.parentElement;
          const group =
            parent instanceof HTMLOptGroupElement ? parent : undefined;
          return {
            value: o.value,
            label: o.label,
            group: group?.label,
            disabled: o.disabled || group?.disabled,
          };
        });
      setSnapshot({ value: field.value, choices });
    }
    read();
    const form = field.form;
    const reset = () => queueMicrotask(read);
    form?.addEventListener("reset", reset);
    return () => form?.removeEventListener("reset", reset);
  }, [props.children, props.value, props.defaultValue]);
  return (
    <Combobox
      {...snapshot}
      name={name}
      label={label}
      inputId={id}
      aria-describedby={describedBy}
      aria-invalid={invalid}
      aria-labelledby={labelledBy}
      className={className}
      title={title}
      disabled={disabled}
      required={required}
      onChange={(value) => {
        const field = native.current!;
        field.value = value;
        field.dispatchEvent(new Event("change", { bubbles: true }));
        if (props.value == null)
          setSnapshot((previous) => ({ ...previous, value: field.value }));
      }}
    >
      <select
        {...props}
        name={name}
        disabled={disabled}
        ref={native}
        hidden
        tabIndex={-1}
        aria-hidden
      />
    </Combobox>
  );
}
