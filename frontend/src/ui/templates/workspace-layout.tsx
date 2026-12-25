"use client";

import { Dialog } from "@/ui/organisms/dialog";
import { useState, type ReactNode } from "react";
import { Menu } from "lucide-react";
import { Link } from "../atoms";
import { IconButton } from "../molecules";
import { Sidebar, type SidebarProps } from "../organisms/sidebar";

export function WorkspaceLayout({
  children,
  ...sidebar
}: SidebarProps & { children: ReactNode }) {
  const { links, current, brand, workspace } = sidebar;
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  return (
    <div className="shell" data-scope={workspace ? "workspace" : "account"}>
      <Link className="skip" href="#content">
        Skip to content
      </Link>
      <aside>
        <Sidebar {...sidebar} />
      </aside>
      <div className="mobile-bar">
        <IconButton
          variant="quiet"
          icon={Menu}
          label="Open menu"
          aria-haspopup="dialog"
          onClick={() => setOpen(true)}
        />
        <span className="mobile-context">
          {workspace && <small>{workspace}</small>}
          {current}
        </span>
        <Link href={links[0][1]} aria-label="AI Gateway home">
          {brand}
        </Link>
      </div>
      {open && (
        <Dialog
          onDismiss={close}
          className="drawer"
          label={workspace ? "Workspace navigation" : "Account navigation"}
        >
          <Sidebar {...sidebar} close={close} />
        </Dialog>
      )}
      <main id="content" tabIndex={-1}>
        <div className="content">{children}</div>
      </main>
    </div>
  );
}
