"use client";

import { organizationHref } from "@/lib/navigation";
import { Icon, Link } from "../atoms";
import { Users, Settings, Plus, Ticket } from "lucide-react";
import { Picker, PickerOption, type PickerChoice } from "./picker";

export type AccountChoice = PickerChoice & { own: boolean };

export function AccountSwitcher({
  account,
  choices,
  canManage,
}: Readonly<{
  account: string;
  canManage: boolean;
  choices: AccountChoice[];
}>) {
  return (
    <Picker
      label="Organization menu"
      value={account}
      href={organizationHref("/workspaces")}
    >
      {(navigate) => (
        <>
          {" "}
          {choices.length > 1 && (
            <div className="workspace-options">
              {choices.map((choice) => (
                <PickerOption
                  key={choice.id}
                  {...{ choice, navigate }}
                  icon={Users}
                >
                  {choice.own && <small>Yours</small>}
                </PickerOption>
              ))}
            </div>
          )}
          {canManage && (
            <Link href={organizationHref("/settings")} onKeyDown={navigate}>
              <Icon icon={Settings} />
              Organization settings
            </Link>
          )}
          <Link href="/o/add" onKeyDown={navigate}>
            <Icon icon={Plus} />
            Create organization
          </Link>
          <Link href="/o/join" onKeyDown={navigate}>
            <Icon icon={Ticket} />
            Join with a code
          </Link>
        </>
      )}
    </Picker>
  );
}
