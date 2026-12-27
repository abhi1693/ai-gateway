import type { AccountInfo } from "@/lib/api/generated";
import { Select } from "@/ui/molecules";

export function WorkspaceFilter({
  workspaces,
  value,
  onChange,
}: Readonly<{
  workspaces: Pick<AccountInfo["workspaces"][number], "id" | "name">[];
  value?: string | null;
  onChange: (id?: string) => void;
}>) {
  return (
    <Select
      aria-label="Workspace"
      value={value ?? ""}
      onChange={(event) => onChange(event.target.value || undefined)}
    >
      <option value="">All workspaces</option>
      {workspaces.map((w) => (
        <option key={w.id} value={w.id}>
          {w.name}
        </option>
      ))}
    </Select>
  );
}
