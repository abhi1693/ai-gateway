import { useState } from "react";
import { Plus } from "lucide-react";
import { Button, Icon, Input, Label } from "@/ui/atoms";
import type { Rules } from "./controls";
import { draftRows } from "@/ui/draft-rows";
import { ModelOrder } from "./model-order";

export function TaskRules({
  rules,
  change,
  models,
  rollout,
  routing,
}: Readonly<{
  rules: Rules;
  change: (rules: Rules) => void;
  models: string[];
  rollout: boolean;
  routing: () => void;
}>) {
  const [rows] = useState(draftRows);
  const blocked = rollout || !models.length;
  return (
    <section className="alias-card">
      <h2>Model order by task</h2>
      {blocked ? (
        <div className="alias-line">
          <small>
            {rollout
              ? "Controlled rollouts can’t use task rules. Remove existing rules or change the strategy."
              : "Choose a model or alias in Routing before adding a task rule."}
          </small>
          <Button onClick={routing}>Go to routing</Button>
        </div>
      ) : (
        <small>
          Matching requests use the models in the order you choose and skip
          classification. Other requests follow the usual route.
        </small>
      )}
      {rules.map((rule, i) => {
        const [task, order] = rule;
        const update = (value: Rules[number]) =>
          change(rules.map((r, n) => (n === i ? rows.replace(r, value) : r)));
        return (
          <div className="alias-rule" key={rows.key(rule)}>
            <div className="alias-line">
              <strong>Rule {i + 1}</strong>
              <Button
                id={"remove-rule-" + i}
                variant="quiet"
                onClick={() => change(rules.filter((_, n) => n !== i))}
              >
                Remove task rule
              </Button>
            </div>
            <div className="alias-fields">
              <Label>
                Exact task ID or routing task
                <Input
                  id={"task-" + i}
                  maxLength={2048}
                  value={task}
                  placeholder="e.g. summarize"
                  required
                  onChange={(e) => update([e.target.value, order])}
                />
              </Label>
              <ModelOrder
                id={"order-" + i}
                models={order}
                available={models}
                onChange={(v) => update([task, v])}
              />
            </div>
          </div>
        );
      })}
      {!blocked && (
        <div className="alias-line">
          <Button
            disabled={rules.length >= 32}
            onClick={() => {
              change([...rules, ["", []]]);
              requestAnimationFrame(() =>
                document.getElementById("task-" + rules.length)?.focus(),
              );
            }}
          >
            <Icon icon={Plus} />
            Add task rule
          </Button>
        </div>
      )}
    </section>
  );
}
