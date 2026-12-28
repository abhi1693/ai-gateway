"use client";

import { Dialog } from "@/ui/organisms/dialog";
import { useState, type ReactNode } from "react";
import { Menu } from "lucide-react";
import { Link } from "../atoms";
import { IconButton } from "../molecules";
import { ScopeBar, type ScopeProps } from "../organisms/scope-bar";
import { Sidebar, type SidebarProps } from "../organisms/sidebar";

export function WorkspaceLayout({
  children,
  scope,
  accountControl,
  ...links
}: Omit<SidebarProps, "label"> & {
  scope: ScopeProps;
  children: ReactNode;
  accountControl?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  const label = scope.workspace ? "Workspace" : "Organization";
  return (
    <div
      className="shell"
      data-scope={scope.workspace ? "workspace" : "account"}
    >
      <Link className="skip" href="#content">
        Skip to content
      </Link>
      <ScopeBar
        {...scope}
        accountControl={accountControl}
        menu={
          <span className="scope-toggle">
            <IconButton
              variant="quiet"
              icon={Menu}
              label="Open menu"
              aria-haspopup="dialog"
              onClick={() => setOpen(true)}
            />
          </span>
        }
      />
      <aside>
        <Sidebar {...links} label={label} />
      </aside>
      {open && (
        <Dialog
          onDismiss={close}
          className="drawer"
          label={label + " navigation"}
        >
          <Sidebar {...links} label={label} close={close} />
        </Dialog>
      )}
      <main id="content" tabIndex={-1}>
        <div className="content">{children}</div>
      </main>
    </div>
  );
}
