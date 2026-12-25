import { useRef, useState, type ReactNode } from "react";
import { Plus } from "lucide-react";
import { Button, Input, Label, Icon } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { Check } from "@/lib/api/generated";

const operators: Record<Check["operator"], string> = {
  exists: "Field exists",
  equals: "Equals a value",
  contains: "Array contains a value",
  equals_field: "Equals another field",
  matches_input: "Matches input field",
  grounded_in: "Text appears in input",
  subset_of: "Values belong to input list",
};

export function Checks({
  items,
  children,
  disabled,
  change,
}: Readonly<{
  items: Check[];
  children: ReactNode;
  disabled: boolean;
  change: (items: Check[]) => void;
}>) {
  // The JSON literal input is uncontrolled. Preserve its association when
  // removing a preceding row, including an unfinished literal.
  const [ids, setIds] = useState(() => items.map((_, i) => i));
  const next = useRef(items.length);
  return (
    <div className="wide alias-checks">
      {items.map((item, i) => {
        const update = (v: Check) =>
          change(items.map((row, k) => (k === i ? v : row)));
        const renderValue = () => {
          if (item.operator === "exists") return null;
          return item.operator === "equals" || item.operator === "contains" ? (
            <Label>
              Value as JSON
              <Input
                required
                id={"literal-" + i}
                name={"literal-" + i}
                defaultValue={JSON.stringify(item.value ?? null)}
                placeholder={'"accepted"'}
              />
            </Label>
          ) : (
            <Label>
              {item.operator === "equals_field"
                ? "Other output pointer"
                : "Input pointer"}
              <Input
                maxLength={256}
                placeholder="/evidence"
                id={"source-" + i}
                value={item.source ?? ""}
                onChange={(e) => update({ ...item, source: e.target.value })}
              />
            </Label>
          );
        };
        return (
          <div className="row" key={ids[i]}>
            <Label>
              Output pointer
              <Input
                id={"path-" + i}
                value={item.path}
                maxLength={256}
                placeholder="/summary"
                onChange={(e) => update({ ...item, path: e.target.value })}
              />
            </Label>
            <Label>
              Check
              <Select
                value={item.operator}
                onChange={(e) =>
                  update({
                    path: item.path,
                    operator: e.target.value as Check["operator"],
                  })
                }
              >
                {Object.entries(operators).map(([k, v]) => (
                  <option value={k} key={k}>
                    {v}
                  </option>
                ))}
              </Select>
            </Label>
            {renderValue()}
            <Button
              type="button"
              onClick={() => {
                setIds(ids.filter((_, k) => k !== i));
                change(items.filter((_, k) => k !== i));
              }}
            >
              Remove check
            </Button>
          </div>
        );
      })}
      {items.length > 0 && (
        <small>
          Use JSON pointers. Leave a pointer blank for the whole document. Input
          checks read the last user message as JSON.
        </small>
      )}
      <div className="alias-position">
        {children}
        <Button
          disabled={disabled || items.length >= 16}
          type="button"
          onClick={() => {
            setIds([...ids, next.current++]);
            change([...items, { path: "", operator: "exists" }]);
            requestAnimationFrame(() =>
              document.getElementById("path-" + items.length)?.focus(),
            );
          }}
        >
          <Icon icon={Plus} /> Add field check
        </Button>
      </div>
    </div>
  );
}
