import type { ReactNode } from "react";
import { ArrowLeft, X, type LucideIcon } from "lucide-react";
import { Icon, Link } from "../atoms";
import { IconButton } from "../molecules";
import { WorkspaceSwitcher, type WorkspaceChoice } from "./workspace-switcher";

export type Destination = readonly [string, string, LucideIcon];
export type SidebarProps = {
  links: readonly Destination[];
  current: string;
  brand: ReactNode;
  accountControl?: ReactNode;
  workspace?: string;
  choices?: WorkspaceChoice[];
};

export function Sidebar({
  links,
  current,
  brand,
  accountControl,
  workspace,
  choices,
  close,
}: SidebarProps & { close?: () => void }) {
  return (
    <div className="rail">
      <div className="rail-heading">
        <Link href={links[0][1]} onClick={close}>
          {brand}
        </Link>
        {close && (
          <IconButton
            variant="quiet"
            label="Close menu"
            icon={X}
            onClick={close}
          />
        )}
      </div>
      {choices && <WorkspaceSwitcher {...{ choices, workspace }} />}
      {workspace && (
        <Link href="/account/workspaces" className="rail-back">
          <Icon icon={ArrowLeft} />
          Account
        </Link>
      )}
      <nav aria-label={workspace ? "Workspace" : "Account"}>
        {links.map(([label, url, glyph]) => (
          <Link
            key={url}
            href={url}
            onClick={close}
            aria-current={current === label ? "page" : undefined}
          >
            <Icon icon={glyph} />
            {label}
          </Link>
        ))}
      </nav>
      {accountControl && <footer>{accountControl}</footer>}
    </div>
  );
}
