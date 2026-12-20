"use client";
import { useRef, type ReactNode } from "react";
import { ArrowLeft, Menu, X, type LucideIcon } from "lucide-react";
import { Icon, IconButton, Link } from "../atoms";
import {
  WorkspaceSwitcher,
  type WorkspaceChoice,
} from "../organisms/workspace-switcher";
type Destination = readonly [string, string, LucideIcon];
export function PageHeader({
  title,
  icon,
  parent,
  action,
}: {
  title: string;
  icon?: ReactNode;
  parent?: Destination;
  action?: ReactNode;
}) {
  return (
    <>
      {parent && (
        <Link className="back-link" href={parent[1]}>
          <Icon icon={ArrowLeft} />
          {parent[0]}
        </Link>
      )}
      <header className="page-header">
        <h1>
          {icon}
          {title}
        </h1>
        {action}
      </header>
    </>
  );
}
export function WorkspaceLayout({
  links,
  current,
  brand,
  accountControl,
  workspace,
  choices,
  children,
}: {
  links: readonly Destination[];
  current: string;
  brand: ReactNode;
  accountControl?: ReactNode;
  workspace?: string;
  choices?: WorkspaceChoice[];
  children: ReactNode;
}) {
  const drawer = useRef<HTMLDialogElement>(null);
  function sidebar(mobile = false) {
    return (
      <div className="rail">
        <div className="rail-heading">
          <Link
            href={links[0][1]}
            onClick={mobile ? () => drawer.current?.close() : undefined}
          >
            {brand}
          </Link>
          {mobile && (
            <IconButton
              variant="quiet"
              label="Close menu"
              icon={X}
              onClick={() => drawer.current?.close()}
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
              onClick={mobile ? () => drawer.current?.close() : undefined}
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
  return (
    <div
      className="shell"
      data-scope={workspace ? "workspace" : "account"}
      data-section={current}
    >
      <Link className="skip" href="#content">
        Skip to content
      </Link>
      <aside>{sidebar()}</aside>
      <div className="mobile-bar">
        <IconButton
          variant="quiet"
          icon={Menu}
          label="Open menu"
          aria-haspopup="dialog"
          onClick={() => drawer.current?.showModal()}
        />
        <span className="mobile-context">
          {workspace && <small>{workspace}</small>}
          {current}
        </span>
        <Link href={links[0][1]} aria-label="AI Router home">
          {brand}
        </Link>
      </div>
      <dialog
        ref={drawer}
        className="drawer"
        aria-label={workspace ? "Workspace navigation" : "Account navigation"}
      >
        {sidebar(true)}
      </dialog>
      <main id="content" tabIndex={-1}>
        <div className="content">{children}</div>
      </main>
    </div>
  );
}
