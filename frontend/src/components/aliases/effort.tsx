import { Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";

const levels = [
  "none",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
  "ultra",
  "persistent",
];

export function Effort({
  name,
  id,
  value,
  label = "Reasoning effort",
  levels: choices = levels,
  change,
}: Readonly<{
  name?: string;
  id?: string;
  value?: string | null;
  label?: string;
  levels?: string[];
  change: (value: string | null) => void;
}>) {
  return (
    <Label>
      {label}
      <Select
        name={name}
        id={id}
        value={value ?? ""}
        onChange={(e) => change(e.target.value || null)}
      >
        <option value="">Model default</option>
        {[...new Set([...choices, ...(value ? [value] : [])])].map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </Select>
    </Label>
  );
}
