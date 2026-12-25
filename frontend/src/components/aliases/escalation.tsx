import { Checkbox } from "@/ui/molecules/fields";
import { Fieldset, Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { EditorProps, Failure } from "./controls";

const failures: Record<Failure, string> = {
  empty_output: "Empty answer",
  incomplete_output: "Incomplete answer",
  invalid_json_object: "Invalid JSON",
  schema_mismatch: "Schema mismatch",
  search_missing: "Missing search",
  check_failed: "Failed field check",
  evaluation_failed: "Evaluator rejection",
};
const reasons = Object.keys(failures) as Failure[];

export function Escalation({
  alias,
  change,
  enabled,
}: EditorProps & { enabled: boolean }) {
  const count = enabled ? (alias.max_attempts ?? 1) : 1;
  const selected = alias.escalate_on ?? reasons;
  return (
    <>
      <Label>
        Maximum answer attempts
        <Select
          name="attempts"
          id="attempts"
          disabled={!enabled}
          value={count}
          onChange={(e) => change({ max_attempts: Number(e.target.value) })}
        >
          <option value={1}>
            {enabled ? "1 · No retry" : "1 · Enable a check to retry"}
          </option>
          <option value={2}>2</option>
          <option value={3}>3</option>
        </Select>
      </Label>
      {count > 1 && (
        <Fieldset className="wide" legend="Retry on">
          <div className="token-limits">
            {reasons.map((reason) => (
              <Checkbox
                key={reason}
                name="escalate_on"
                value={reason}
                checked={selected.includes(reason)}
                onChange={(e) =>
                  change({
                    escalate_on: e.target.checked
                      ? [...selected, reason]
                      : selected.filter((item) => item !== reason),
                  })
                }
              >
                {failures[reason]}
              </Checkbox>
            ))}
          </div>
          <small>
            Refusals always stop the request. Each additional answer counts
            toward the call limit.
          </small>
        </Fieldset>
      )}
    </>
  );
}
