import { organizationHref } from "@/lib/navigation";
import type { ReactNode } from "react";
import { Link } from "../atoms";
import type { PickerChoice } from "./picker";
import { AccountSwitcher } from "./account-switcher";
import { WorkspaceSwitcher, type WorkspaceChoice } from "./workspace-switcher";

export type ScopeProps = {
  mark: ReactNode;
  account: string;
  accounts: PickerChoice[];
  workspace?: string;
  choices: WorkspaceChoice[];
  canCreate: boolean;
};

/** Where you are: the account, then the workspace open inside it. */
export function ScopeBar({
  mark,
  account,
  accounts,
  workspace,
  choices,
  canCreate,
  menu,
  accountControl,
}: ScopeProps & { menu: ReactNode; accountControl?: ReactNode }) {
  return (
    <header className="scope-bar">
      {menu}
      <Link
        href={organizationHref("/workspaces")}
        className="scope-mark"
        aria-label="AI Gateway home"
      >
        {mark}
      </Link>
      <nav aria-label="Current organization and workspace">
        <AccountSwitcher
          account={account}
          choices={accounts}
          canManage={canCreate}
        />
        {workspace && (
          <>
            <span className="scope-divider" aria-hidden>
              /
            </span>
            <WorkspaceSwitcher {...{ workspace, choices, canCreate }} />
          </>
        )}
      </nav>
      {accountControl}
    </header>
  );
}
