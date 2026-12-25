import { Plus } from "lucide-react";
import { Button, Icon, Label, Textarea } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Checkbox } from "@/ui/molecules/fields";
import type { Alias, Catalog } from "@/lib/api/generated";
import { Checks } from "./checks";
import { checksAnswers, type EditorProps } from "./controls";
import { Escalation } from "./escalation";
import { EvaluationModel } from "./evaluation-model";
import { Features } from "./features";

export function AliasResponses({
  searxng,
  alias,
  change,
  schema,
  setSchema,
  catalog,
  connections,
}: EditorProps & {
  searxng: boolean;
  schema: string | null;
  setSchema: (value: string | null) => void;
  catalog: Catalog[];
  connections: string[];
}) {
  const checking = checksAnswers(alias, schema);
  const json = alias.structured_output !== "deny";
  return (
    <div className="alias-columns">
      <div className="alias-stack">
        <section className="alias-card">
          <h2>Output and retries</h2>
          <div className="alias-fields">
            <Label>
              Structured output
              <Select
                name="structured_output"
                id="structured-output"
                value={alias.structured_output ?? "allow"}
                onChange={(e) =>
                  change({
                    structured_output: e.target
                      .value as Alias["structured_output"],
                  })
                }
              >
                <option value="allow">When requested</option>
                <option value="require">Require JSON</option>
                <option value="deny">Disabled</option>
              </Select>
            </Label>
            <Escalation alias={alias} change={change} enabled={checking} />
          </div>
          <div>
            <Checkbox
              name="streaming"
              checked={alias.streaming !== false}
              onChange={(e) => change({ streaming: e.target.checked })}
            >
              Allow streaming
            </Checkbox>
            <Checkbox
              checked={!!alias.validate_output}
              onChange={(e) => change({ validate_output: e.target.checked })}
            >
              Check completion and structured output before delivery
            </Checkbox>
            <EvaluationModel
              alias={alias}
              change={change}
              connections={connections}
              catalog={catalog}
            />
          </div>
          {checking && alias.streaming !== false && (
            <small>
              Checks hold streamed answers until validation finishes.
            </small>
          )}
        </section>
        {(json || schema !== null || !!alias.checks?.length) && (
          <section className="alias-card">
            <h2>JSON checks</h2>
            {schema !== null && (
              <>
                <Label>
                  Output schema
                  <Textarea
                    className="json-input"
                    id="output-schema"
                    value={schema}
                    required
                    onChange={(e) => setSchema(e.target.value)}
                    rows={6}
                    spellCheck={false}
                    placeholder='{"type":"object","required":["summary"]}'
                  />
                </Label>
                <div className="alias-line">
                  <Checkbox
                    name="send_schema"
                    checked={!!alias.send_schema}
                    onChange={(e) => change({ send_schema: e.target.checked })}
                  >
                    Send schema to the provider for generation
                  </Checkbox>
                  <Button
                    variant="quiet"
                    onClick={() => {
                      setSchema(null);
                      change({ send_schema: false });
                    }}
                  >
                    Remove schema
                  </Button>
                </div>
              </>
            )}
            <Checks
              items={alias.checks ?? []}
              change={(checks) => change({ checks })}
              disabled={!json}
            >
              {schema === null && json && (
                <Button
                  onClick={() => {
                    setSchema("");
                    requestAnimationFrame(() =>
                      document.getElementById("output-schema")?.focus(),
                    );
                  }}
                >
                  <Icon icon={Plus} />
                  Add schema
                </Button>
              )}
            </Checks>
          </section>
        )}
      </div>
      <Features
        searxng={searxng}
        alias={alias}
        change={change}
        catalog={catalog}
      />
    </div>
  );
}
