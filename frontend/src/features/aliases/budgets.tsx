import { Checkbox } from "@/ui/molecules/fields";
import { Input, Label } from "@/ui/atoms";
import { budgets, type EditorProps } from "./controls";

export function Budgets({ alias, change }: Readonly<EditorProps>) {
  return (
    <section className="alias-card">
      <h2>Request limits</h2>
      <small>
        Calls include classification, answers and reviews. Search and token
        totals cover all attempts.
      </small>
      <div className="alias-fields">
        {budgets.map(([k, label, min, max]) => (
          <Label key={k}>
            {label}
            <Input
              type="number"
              min={min}
              max={max}
              id={k}
              name={k}
              defaultValue={
                k === "quota_reserve_pct" && !alias[k] ? "" : (alias[k] ?? "")
              }
              placeholder="No limit"
              onChange={(e) =>
                change({
                  [k]: e.target.value === "" ? null : Number(e.target.value),
                })
              }
            />
          </Label>
        ))}
      </div>
      {!!alias.max_output_tokens && (
        <small>An output token limit excludes Codex.</small>
      )}
      {!!alias.quota_reserve_pct && (
        <small>Quota reserves require current provider limits.</small>
      )}
      {alias.max_web_operations != null && (
        <small>Web operations include searches, page opens and finds.</small>
      )}
      <Checkbox
        name="strict_limits"
        checked={!!alias.strict_limits}
        onChange={(e) => change({ strict_limits: e.target.checked })}
      >
        Reject requests if a limit can only be estimated or checked after use
      </Checkbox>
    </section>
  );
}
