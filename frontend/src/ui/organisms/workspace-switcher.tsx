"use client";

import { organizationHref } from "@/lib/navigation";
import { useState } from "react";
import { PanelsTopLeft, Plus, Settings2 } from "lucide-react";
import { Icon, Link } from "../atoms";
import { SearchField } from "../molecules/fields";
import {
  Picker,
  PickerOption,
  type PickerChoice,
  type PickerKeys,
} from "./picker";

export type WorkspaceChoice = PickerChoice & { isDefault: boolean };

function Choices({
  choices,
  navigate,
}: Readonly<{ choices: WorkspaceChoice[]; navigate: PickerKeys }>) {
  // The menu unmounts on close, so each opening starts with every workspace.
  const [search, setSearch] = useState("");
  const matches = choices.filter((w) =>
    w.label.toLowerCase().includes(search.toLowerCase().trim()),
  );
  return (
    <>
      <SearchField
        onKeyDown={navigate}
        label="Find workspace"
        autoFocus
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      <div className="workspace-options">
        {matches.map((choice) => (
          <PickerOption
            key={choice.id}
            {...{ choice, navigate }}
            icon={PanelsTopLeft}
          >
            {choice.isDefault && <small>Default</small>}
          </PickerOption>
        ))}
        {!matches.length && <small>No matching workspace</small>}
      </div>
    </>
  );
}

export function WorkspaceSwitcher({
  workspace,
  choices,
  canCreate = true,
}: Readonly<{
  workspace: string;
  choices: WorkspaceChoice[];
  canCreate?: boolean;
}>) {
  return (
    <Picker label="Switch workspace" value={workspace} href="/overview">
      {(navigate) => (
        <>
          <Choices {...{ choices, navigate }} />
          <Link onKeyDown={navigate} href={organizationHref("/workspaces")}>
            <Icon icon={Settings2} />
            Manage workspaces
          </Link>
          {canCreate && (
            <Link
              onKeyDown={navigate}
              href={organizationHref("/workspaces/add")}
            >
              <Icon icon={Plus} />
              New workspace
            </Link>
          )}
        </>
      )}
    </Picker>
  );
}
