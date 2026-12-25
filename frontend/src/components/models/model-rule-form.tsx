import { fieldText } from "@/lib/field-value";
import { visit } from "@/lib/navigation";
import { modelKey as key } from "@/components/model-link";
import { Form, Button, Link, Input, Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { MetadataForm } from "./metadata-form";
import { href, type Model } from "@/components/workspace-models";
import { Features } from "@/components/features/features";
import { Panel } from "@/components/workspace/panel";
import type { Context } from "@/components/workspace/context";
import { useSaveModelRule } from "@/lib/api/generated";

export function ModelRuleForm({
  ctx,
  row,
  names,
  entries,
  target,
  setTarget,
}: Readonly<{
  ctx: Context;
  row?: Model;
  names: string[];
  entries: Model[];
  target: string;
  setTarget: (value: string) => void;
}>) {
  const { busy, run, options } = ctx;
  const save = useSaveModelRule({ request: options });
  const choices = entries.filter(
    (m) => m.provider === target && m.visible && !m.explicit,
  );
  if (!names.length)
    return (
      <Panel title="No providers">
        <Link href="/providers/connections/add">Connect a provider</Link> to
        discover models.
      </Panel>
    );

  return (
    <>
      {row && <Features ctx={ctx} name={row.provider} model={row.name} edit />}
      {row?.info && (
        <MetadataForm
          ctx={ctx}
          provider={row.provider}
          model={row.name}
          info={row.info}
        />
      )}
      <Panel title={row?.name ?? "New access rule"}>
        <Form
          onSubmit={(fields) => {
            const name = row?.provider ?? target;
            const model = row?.name ?? fieldText(fields.get("model"));
            void run(
              async () => {
                await save.mutateAsync({
                  name,
                  data: { model, enabled: fields.get("access") === "enabled" },
                });
                visit("/models/" + key(name, model));
              },
              row?.explicit
                ? "Model access rule updated."
                : "Model access rule created.",
            );
          }}
        >
          {row ? (
            <Label>
              Provider
              <Input readOnly value={row.provider} />
            </Label>
          ) : (
            <>
              <Label>
                Provider
                <Select
                  value={target}
                  onChange={(e) => setTarget(e.target.value)}
                >
                  {names.map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </Select>
              </Label>
              <Label>
                Model
                <Select name="model" required key={target} defaultValue="">
                  <option value="" disabled>
                    {choices.length
                      ? "Choose a model"
                      : "No models without rules"}
                  </option>
                  {choices.map((m) => (
                    <option key={m.name}>{m.name}</option>
                  ))}
                </Select>
              </Label>
            </>
          )}
          <Label>
            Access
            <Select
              name="access"
              defaultValue={row?.enabled ? "enabled" : "disabled"}
            >
              <option value="enabled">Enabled</option>
              <option value="disabled">Disabled</option>
            </Select>
          </Label>
          <div className="actions wide">
            <Link
              variant="secondary"
              href={row ? href(row) : "/models?view=workspace"}
            >
              Cancel
            </Link>
            <Button
              type="submit"
              variant="primary"
              disabled={busy || (!row && !choices.length)}
            >
              Save rule
            </Button>
          </div>
        </Form>
      </Panel>
    </>
  );
}
