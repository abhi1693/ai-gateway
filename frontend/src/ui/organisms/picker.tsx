"use client";

import {
  type FocusEvent,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { Check, ChevronsUpDown, type LucideIcon } from "lucide-react";
import { nextOption } from "../option-navigation";
import { Button, Icon, Link } from "../atoms";

export type PickerChoice = {
  id: string;
  label: string;
  href: string;
  current: boolean;
};

export type PickerKeys = (event: KeyboardEvent<HTMLElement>) => void;

export function usePicker() {
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    function outside(e: PointerEvent) {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  const navigate: PickerKeys = (e) => {
    if (!open || !root.current) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      trigger.current?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      const items = Array.from(
        root.current.querySelectorAll<HTMLElement>(
          ".scope-menu a, .scope-menu button:enabled",
        ),
      );
      if (!items.length) return;
      e.preventDefault();
      const index = items.indexOf(e.target as HTMLElement);
      const next = nextOption(
        items.length,
        index,
        e.key === "ArrowDown" ? 1 : -1,
      );
      items[next]?.focus();
    }
  };
  return {
    open,
    id,
    navigate,
    rootProps: {
      ref: root,
      onBlur: (e: FocusEvent<HTMLDivElement>) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
      },
    },
    triggerProps: {
      ref: trigger,
      onKeyDown: navigate,
      onClick: () => setOpen(!open),
      "aria-expanded": open,
      "aria-controls": open ? id : undefined,
    },
  };
}

/**
 * One level of the header path. The name opens that level and the button beside
 * it lists alternatives. Arrow keys move between them, Escape closes.
 */
export function Picker({
  label,
  value,
  href,
  children,
}: Readonly<{
  label: string;
  value: string;
  href: string;
  children?: (navigate: PickerKeys) => ReactNode;
}>) {
  const { rootProps, triggerProps, navigate, open, id } = usePicker();
  return (
    <div className="scope-picker" {...rootProps}>
      <Link href={href} className="scope-name" title={value}>
        {value}
      </Link>
      {children && (
        <Button
          variant="quiet"
          className="square"
          {...triggerProps}
          aria-label={label}
          title={label}
        >
          <Icon icon={ChevronsUpDown} />
        </Button>
      )}
      {open && children && (
        <div className="scope-menu" id={id}>
          {children(navigate)}
        </div>
      )}
    </div>
  );
}

export function PickerOption({
  choice,
  icon,
  navigate,
  children,
}: Readonly<{
  choice: PickerChoice;
  icon: LucideIcon;
  navigate: PickerKeys;
  children?: ReactNode;
}>) {
  return (
    <Link
      onKeyDown={navigate}
      href={choice.href}
      aria-current={choice.current ? "true" : undefined}
    >
      <Icon icon={icon} />
      <span>
        {choice.label}
        {children}
      </span>
      {choice.current && <Icon icon={Check} />}
    </Link>
  );
}
