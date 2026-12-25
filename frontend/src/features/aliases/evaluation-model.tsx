import { enabledModels } from "./graph";
import { Checkbox } from "@/ui/molecules/fields";
import { Label, Textarea } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { Catalog } from "@/lib/api/generated";
import type { EditorProps } from "./controls";

export function EvaluationModel({
  alias,
  change,
  connections,
  catalog,
}: EditorProps & {
  connections: string[];
  catalog: Catalog[];
}) {
  const reviewer = alias.evaluator;
  const models = reviewer ? enabledModels(catalog, reviewer.connection) : [];
  return (
    <>
      <Checkbox
        id="use-evaluator"
        checked={!!reviewer}
        onChange={(e) =>
          change({
            evaluator: e.target.checked
              ? { connection: "", model: "", criteria: "" }
              : null,
          })
        }
      >
        Review each answer with a model
      </Checkbox>
      {reviewer && (
        <div className="alias-fields">
          <small className="wide">
            The reviewer receives the latest user message and proposed answer.
            Each review uses the caller’s grants and budget.
          </small>
          <Label>
            Evaluator provider account
            <Select
              id="review-account"
              name="review_connection"
              required
              value={reviewer.connection}
              onChange={(e) =>
                change({
                  evaluator: {
                    ...reviewer,
                    connection: e.target.value,
                    model: "",
                  },
                })
              }
            >
              <option value="">Choose a provider account</option>
              {connections.map((v) => (
                <option value={v} key={v}>
                  {v}
                </option>
              ))}
            </Select>
          </Label>
          <Label>
            Evaluator model
            <Select
              required
              id="review-model"
              name="review_model"
              disabled={!reviewer.connection}
              value={reviewer.model}
              onChange={(e) =>
                change({ evaluator: { ...reviewer, model: e.target.value } })
              }
            >
              <option value="">Choose a model</option>
              {reviewer.model && !models.includes(reviewer.model) && (
                <option disabled value={reviewer.model}>
                  {reviewer.model} · Unavailable
                </option>
              )}
              {models.map((v) => (
                <option key={v} value={v}>
                  {v}
                </option>
              ))}
            </Select>
          </Label>
          <Label className="wide">
            Acceptance criteria
            <Textarea
              id="review-criteria"
              required
              name="criteria"
              rows={3}
              maxLength={1024}
              value={reviewer.criteria}
              onChange={(e) =>
                change({ evaluator: { ...reviewer, criteria: e.target.value } })
              }
              placeholder="Every claim must be supported by the supplied evidence."
            />
          </Label>
        </div>
      )}
    </>
  );
}
