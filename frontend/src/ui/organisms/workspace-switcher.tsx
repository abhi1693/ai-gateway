"use client";

import { type KeyboardEvent, useId, useRef, useState, useEffect } from "react";
import {
  Check,
  ChevronsUpDown,
  CircleUserRound,
  PanelsTopLeft,
  Settings2,
  Plus,
} from "lucide-react";
import { Button, Icon, Link } from "../atoms";
import { SearchField } from "../molecules/fields";

export type WorkspaceChoice = {
  id: string;
  label: string;
  href: string;
  current: boolean;
  isDefault: boolean;
};

export function WorkspaceSwitcher({
  workspace,
  choices,
}: Readonly<{
  workspace?: string;
  choices: WorkspaceChoice[];
}>) {
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const id = useId();
  const matches = choices.filter((w) =>
    w.label.toLowerCase().includes(search.toLowerCase().trim()),
  );
  useEffect(() => {
    if (!open) return;
    function outside(e: PointerEvent) {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  function navigate(e: KeyboardEvent<HTMLElement>) {
    if (!open || !root.current) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      trigger.current?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      const items = Array.from(
        root.current.querySelectorAll<HTMLAnchorElement>("a"),
      );
      if (!items.length) return;
      e.preventDefault();
      const index = items.indexOf(e.target as HTMLAnchorElement);
      function nextIndex() {
        if (index < 0) return e.key === "ArrowDown" ? 0 : items.length - 1;
        return (
          (index + (e.key === "ArrowDown" ? 1 : -1) + items.length) %
          items.length
        );
      }
      items[nextIndex()].focus();
    }
  }
  return (
    <div
      className="workspace-picker"
      ref={root}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
      }}
    >
      <Button
        onKeyDown={navigate}
        type="button"
        ref={trigger}
        onClick={() => {
          setSearch("");
          setOpen(!open);
        }}
        aria-label="Switch workspace"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        title={workspace ?? "All workspaces"}
      >
        <Icon icon={workspace ? PanelsTopLeft : CircleUserRound} />
        <span>
          <small>{workspace ? "Workspace" : "Account"}</small>
          <strong>{workspace ?? "All workspaces"}</strong>
        </span>
        <Icon icon={ChevronsUpDown} />
      </Button>
      {open && (
        <div className="workspace-popover" id={id}>
          <div className="switch-label">Workspaces</div>
          <SearchField
            onKeyDown={navigate}
            label="Find workspace"
            autoFocus
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <div className="workspace-options">
            {matches.map((w) => (
              <Link
                onKeyDown={navigate}
                key={w.id}
                href={w.href}
                aria-current={w.current ? "true" : undefined}
              >
                <Icon icon={PanelsTopLeft} />
                <span>
                  {w.label}
                  {w.isDefault && <small>Default</small>}
                </span>
                {w.current && <Icon icon={Check} />}
              </Link>
            ))}
            {!matches.length && <small>No matching workspace</small>}
          </div>
          <Link onKeyDown={navigate} href="/account/workspaces">
            <Icon icon={Settings2} />
            Manage workspaces
          </Link>
          <Link onKeyDown={navigate} href="/account/workspaces?new=1">
            <Icon icon={Plus} />
            New workspace
          </Link>
        </div>
      )}
    </div>
  );
}
