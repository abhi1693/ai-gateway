import { Checkbox } from "@/ui/molecules/fields";
import { Input, Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { Context } from "@/components/workspace/context";
import type { EditorProps } from "./controls";

export function DecisionModel({
  alias,
  change,
  data,
  models,
  allowedModels,
  loading,
}: EditorProps & {
  data: Context["data"];
  models: string[];
  allowedModels: string[];
  loading: boolean;
}) {
  const { connection = "", model = "" } = alias.decision ?? {};
  const preferred = alias.routine_tiebreak;
  return (
    <section className="alias-card">
      <h2>Task classification</h2>
      <small>
        The decision model receives the routing task or the latest user message.
        This extra call counts toward the caller’s budget.
      </small>
      <div className="alias-fields">
        <Label>
          Decision provider account
          <Select
            id="decision-account"
            required
            value={connection}
            onChange={(e) =>
              change({ decision: { connection: e.target.value, model: "" } })
            }
          >
            <option value="">Choose a provider account</option>
            {[
              ...data.subscriptions,
              ...data.managed_accounts,
              ...Object.keys(data.providers),
            ].map((n) => (
              <option key={n} value={n}>
                {n}
                {data.providers[n]?.provider_id === "typesafe"
                  ? " · TypeSafe"
                  : ""}
              </option>
            ))}
          </Select>
        </Label>
        <Label>
          Decision model
          <Select
            id="decision-model"
            required
            value={model}
            disabled={!connection || loading}
            onChange={(e) =>
              change({ decision: { connection, model: e.target.value } })
            }
          >
            <option value="">
              {connection && !loading && !models.length
                ? "No enabled models"
                : "Choose a model"}
            </option>
            {model && !models.includes(model) && (
              <option value={model} disabled>
                {model}
                {!loading && " · Unavailable"}
              </option>
            )}
            {models.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </Select>
        </Label>
        <Label>
          Preferred model for tied routine tasks
          <Select
            id="routine-tiebreak"
            name="routine_tiebreak"
            value={preferred ?? ""}
            onChange={(e) =>
              change({ routine_tiebreak: e.target.value || null })
            }
          >
            <option value="">Use standard tie order</option>
            {preferred && !allowedModels.includes(preferred) && (
              <option value={preferred} disabled>
                {preferred} · Unavailable
              </option>
            )}
            {allowedModels.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </Select>
        </Label>
        <Label>
          Cache decisions (seconds)
          <Input
            type="number"
            id="cache"
            name="cache"
            min={0}
            max={86400}
            placeholder="0"
            value={alias.decision_cache_seconds ?? ""}
            onChange={(e) =>
              change({
                decision_cache_seconds: e.target.value
                  ? Number(e.target.value)
                  : undefined,
              })
            }
          />
        </Label>
      </div>
      <Checkbox
        name="task_only"
        checked={!!alias.task_only}
        onChange={(e) => change({ task_only: e.target.checked })}
      >
        Require a task ID or routing task to keep messages out of classification
      </Checkbox>
    </section>
  );
}
