"use client";

import {
  Fragment,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentProps,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { comboAction, nextOption } from "../option-navigation";
import { Input } from "../atoms/input";
import { Check, ChevronDown, Search } from "lucide-react";

export type Choice = {
  value: string;
  label: string;
  group?: string;
  disabled?: boolean;
  icon?: ReactNode;
};

type PickerProps = {
  choices: Choice[];
  value: string;
  label?: string;
  inputId?: string;
  disabled?: boolean;
  required?: boolean;
  name?: string;
  className?: string;
  title?: string;
  "aria-invalid"?: ComponentProps<"input">["aria-invalid"];
  "aria-describedby"?: string;
  "aria-labelledby"?: string;
  onChange: (value: string) => void;
  children?: ReactNode;
};

function usePopup(
  open: boolean,
  field: RefObject<HTMLInputElement | null>,
  panel: RefObject<HTMLDivElement | null>,
) {
  useLayoutEffect(() => {
    const anchor = field.current;
    const box = panel.current;
    if (!open || !anchor || !box) return;
    // The top layer escapes scroll containers and stays inside a modal's focus scope.
    box.showPopover?.();
    const viewport = window.visualViewport;
    function position() {
      if (!anchor || !box) return;
      const rect = anchor.getBoundingClientRect();
      const x = viewport?.offsetLeft ?? 0;
      const y = viewport?.offsetTop ?? 0;
      const right =
        x + (viewport?.width ?? document.documentElement.clientWidth);
      const bottom = y + (viewport?.height ?? window.innerHeight);
      const below = bottom - rect.bottom - 12;
      const above = rect.top - y - 12;
      const higher = below < 248 && above > below;
      const width = Math.min(Math.max(rect.width, 264), right - x - 16);
      Object.assign(box.style, {
        width: width + "px",
        left: Math.max(x + 8, Math.min(rect.left, right - width - 8)) + "px",
        maxHeight: Math.min(360, Math.max(104, higher ? above : below)) + "px",
        top: higher ? "auto" : rect.bottom + 4 + "px",
        bottom: higher ? window.innerHeight - rect.top + 4 + "px" : "auto",
      });
    }
    const move = (e: Event) => {
      if (e.target !== box) position();
    };
    position();
    box.querySelector("input")?.focus({ preventScroll: true });
    const observer = new ResizeObserver(position);
    observer.observe(anchor);
    document.addEventListener("scroll", move, true);
    window.addEventListener("resize", position);
    viewport?.addEventListener("resize", position);
    viewport?.addEventListener("scroll", position);
    return () => {
      observer.disconnect();
      document.removeEventListener("scroll", move, true);
      window.removeEventListener("resize", position);
      viewport?.removeEventListener("resize", position);
      viewport?.removeEventListener("scroll", position);
      box.hidePopover?.();
    };
  }, [open, field, panel]);
}

const clean = (text: string) =>
  text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();

export function Combobox({
  label,
  inputId,
  value,
  choices,
  disabled,
  required,
  name,
  onChange,
  children,
  ...props
}: Readonly<PickerProps>) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState<string | null>(null);
  const [active, setActive] = useState<number | null>(null);
  const selected = choices.find((o) => o.value === value);
  const open = !disabled && query !== null;
  const terms = clean(query ?? "")
    .split(/\s+/)
    .filter(Boolean);
  // Keep indexes stable as the first key opens a list with a hidden placeholder.
  const items = choices.filter((o) => {
    if (o.disabled && o.value === "") return false;
    if (!terms.length) return true;
    const match = clean([o.group, o.label, o.value].join(" "));
    return terms.every((t) => match.includes(t));
  });
  const first = items.findIndex((o) => !o.disabled);
  const current = selected && !selected.disabled ? items.indexOf(selected) : -1;
  const fallbackIndex = query || current < 0 ? first : current;
  const index =
    active !== null && items[active] && !items[active].disabled
      ? active
      : fallbackIndex;
  usePopup(open, input, menu);
  useLayoutEffect(() => {
    if (open && index >= 0)
      document
        .getElementById(id + "-" + index)
        ?.scrollIntoView({ block: "nearest" });
  }, [id, index, open, query]);
  useLayoutEffect(() => {
    if (disabled) close();
    input.current?.setCustomValidity(
      required && (!selected?.value || selected.disabled)
        ? "Choose an option."
        : "",
    );
  }, [disabled, required, selected?.value, selected?.disabled]);
  function close() {
    setQuery(null);
    setActive(null);
  }
  function dismiss() {
    input.current?.focus({ preventScroll: true });
    close();
  }
  function choose(item: Choice) {
    if (item.disabled) return;
    dismiss();
    onChange(item.value);
  }
  function move(direction: 1 | -1, start: number) {
    const next = nextOption(
      items.length,
      start,
      direction,
      (i) => !!items[i].disabled,
    );
    if (next >= 0) setActive(next);
  }
  function arrow(direction: 1 | -1) {
    if (open) return move(direction, index);
    setQuery("");
    if (current < 0) move(direction, -1);
  }
  function keyboard(e: KeyboardEvent<HTMLInputElement>) {
    if (e.nativeEvent.isComposing || disabled) return;
    const action = comboAction(e.key, open, !!query);
    if (!action) return;
    if (action !== "leave") e.preventDefault();
    switch (action) {
      case "dismiss":
        e.stopPropagation();
        return dismiss();
      case "leave":
        return dismiss();
      case "open":
        return setQuery("");
      case "select":
        if (index >= 0) choose(items[index]);
        return;
      case "next":
        return arrow(1);
      case "previous":
        return arrow(-1);
      case "first":
        return move(1, -1);
      case "last":
        return move(-1, -1);
    }
  }
  const activeId = open && index >= 0 ? id + "-" + index : undefined;
  return (
    <span
      className="ui-select"
      data-name={name}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) close();
      }}
    >
      {selected?.icon && (
        <span aria-hidden className="combo-icon">
          {selected.icon}
        </span>
      )}
      <Input
        {...props}
        ref={input}
        onKeyDown={keyboard}
        id={inputId}
        className={["combo-input", props.className].filter(Boolean).join(" ")}
        role="combobox"
        aria-label={label}
        aria-controls={open ? id : undefined}
        aria-expanded={open}
        aria-autocomplete="list"
        aria-required={required}
        data-value={value}
        disabled={disabled}
        autoComplete="off"
        spellCheck={false}
        value={selected?.label ?? ""}
        placeholder="Choose an option"
        onClick={() => (open ? close() : setQuery(""))}
        onFocus={(e) => e.target.select()}
        onChange={(e) => {
          // Typing directly on the trigger starts a search without changing
          // the submitted value. Only choosing a listed item commits it.
          e.stopPropagation();
          setQuery(e.target.value);
          setActive(null);
        }}
      />
      <ChevronDown aria-hidden strokeWidth={1.8} className="combo-arrow" />
      {children}
      {open && (
        <div ref={menu} className="combo-popup" popover="manual">
          <div className="combo-search">
            <Search aria-hidden />
            <Input
              type="search"
              onKeyDown={keyboard}
              onClick={(e) => e.stopPropagation()}
              aria-label="Search options"
              placeholder="Search…"
              autoComplete="off"
              spellCheck={false}
              value={query}
              aria-controls={id}
              aria-activedescendant={activeId}
              onChange={(e) => {
                e.stopPropagation();
                setQuery(e.target.value);
                setActive(null);
              }}
            />
            <span aria-live="polite">
              {items.length} {items.length === 1 ? "option" : "options"}
            </span>
          </div>
          <div
            id={id}
            role="listbox"
            className="combo-options"
            aria-label={label ? label + " options" : "Options"}
          >
            {items.map((item, i) => (
              <Fragment key={item.value}>
                {item.group && item.group !== items[i - 1]?.group && (
                  <span className="combo-group">{item.group}</span>
                )}
                <button
                  type="button"
                  tabIndex={-1}
                  role="option"
                  id={id + "-" + i}
                  aria-selected={item.value === value}
                  aria-disabled={item.disabled || undefined}
                  data-value={item.value}
                  data-active={index === i}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    choose(item);
                  }}
                >
                  {item.icon}
                  <span>{item.label}</span>
                  {item.value === value && (
                    <Check aria-hidden className="combo-check" />
                  )}
                </button>
              </Fragment>
            ))}
            {!items.length && (
              <div role="option" aria-selected={false} aria-disabled="true">
                No matches
              </div>
            )}
          </div>
        </div>
      )}
    </span>
  );
}
