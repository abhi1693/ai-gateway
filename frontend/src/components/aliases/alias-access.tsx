import { Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { EditorProps } from "./controls";
import { aliasStatus } from "./graph";

export function AliasAccess({ alias, change }: Readonly<EditorProps>) {
  return (
    <Label>
      Access
      <Select
        id="alias-access"
        value={aliasStatus(alias)}
        onChange={(e) => {
          const access = e.target.value;
          // Pausing an alias must preserve its publication setting.
          change(
            access === "Disabled"
              ? { enabled: false }
              : {
                  enabled: true,
                  published: access === "Published",
                },
          );
        }}
      >
        <option value="Published">Published · Clients and aliases</option>
        <option value="Internal">Internal · Other aliases only</option>
        <option value="Disabled">Disabled · No requests</option>
      </Select>
    </Label>
  );
}
