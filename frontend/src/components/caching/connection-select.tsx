import { Select } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import type { WorkspaceCaching } from "@/lib/api/generated";
import { connectionName } from "./policy";

export function ConnectionSelect({
  config,
  value,
  change,
  inherit = false,
}: Readonly<{
  config: WorkspaceCaching;
  value: string;
  change: (id: string) => void;
  inherit?: boolean;
}>) {
  const missing =
    value !== "inherit" && !config.connections.some((c) => c.id === value);
  return (
    <Field
      label={inherit ? "Cache connection" : "Default cache"}
      error={
        missing ? "Choose a replacement for the disconnected cache." : undefined
      }
    >
      {(p) => (
        <Select {...p} value={value} onChange={(e) => change(e.target.value)}>
          {inherit && (
            <option value="inherit">Inherit · {connectionName(config)}</option>
          )}
          {missing && (
            <option value={value} disabled>
              Unavailable
            </option>
          )}
          {config.connections.map((c) => (
            <option key={c.id} value={c.id} disabled={!c.available}>
              {c.name}
              {!c.available ? " · unavailable" : ""}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
}
