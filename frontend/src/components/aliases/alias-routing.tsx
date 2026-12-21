import { Input, Label } from "@/ui/atoms";
import type { Context } from "@/components/workspace/context";
import { AliasAccess } from "./alias-access";
import { changeStrategy, type EditorProps } from "./controls";
import { DecisionModel } from "./decision-model";
import { FailoverControls } from "./failover-controls";
import { RoutingOptions } from "./routing-options";
import { ScoreWeights } from "./score-weights";
import { strategyDescription } from "./strategies";
import { StrategyPicker } from "./strategy-picker";
import { TargetEditor, type Destinations } from "./target-editor";

export function AliasRouting({
  alias,
  change,
  name,
  setName,
  editing,
  data,
  models,
  decisionModels,
  ...sources
}: EditorProps &
  Omit<Destinations, "graph"> & {
    name: string;
    setName: (name: string) => void;
    editing: boolean;
    data: Context["data"];
    models: string[];
    decisionModels: string[];
  }) {
  const strategy = alias.strategy ?? "direct";
  return (
    <div className="alias-stack">
      <section className="alias-card">
        <div className="alias-fields alias-identification">
          <Label>
            Alias name
            <Input
              id="alias-name"
              name="name"
              required
              maxLength={48}
              placeholder="e.g. research"
              autoComplete="off"
              spellCheck={false}
              value={name}
              readOnly={editing}
              onChange={(e) => setName(e.target.value)}
            />
          </Label>
          <StrategyPicker
            strategy={strategy}
            change={(s) => change(changeStrategy(alias, s))}
          />
          <AliasAccess alias={alias} change={change} />
        </div>
        {strategy !== "direct" && (
          <small className="wide">{strategyDescription(strategy)}</small>
        )}
        {strategy === "canary" && (
          <div className="alias-fields">
            <Label>
              Candidate traffic (%)
              <Input
                id="trial-percent"
                name="trial_percent"
                type="number"
                required
                min={0}
                max={50}
                defaultValue={alias.trial_percent ?? 0}
                onChange={(e) =>
                  change({ trial_percent: Number(e.target.value) })
                }
              />
            </Label>
            <small>
              Set to 0% to pause. Traffic can pause automatically if acceptance
              falls.
            </small>
          </div>
        )}
        <TargetEditor
          name={name}
          alias={alias}
          change={change}
          graph={data.aliases}
          {...sources}
        />
        <RoutingOptions alias={alias} change={change} models={models} />
        <Label>
          <span>
            Description <span className="optional">(optional)</span>
          </span>
          <Input
            aria-label="Description"
            name="description"
            placeholder="What is this alias for?"
            maxLength={512}
            value={alias.description ?? ""}
            onChange={(e) => change({ description: e.target.value })}
          />
        </Label>
      </section>
      <FailoverControls alias={alias} change={change} />
      {strategy === "intent" && (
        <DecisionModel
          alias={alias}
          change={change}
          data={data}
          models={decisionModels}
          allowedModels={models}
          loading={sources.loading}
        />
      )}
      {strategy === "custom" && <ScoreWeights alias={alias} change={change} />}
    </div>
  );
}
