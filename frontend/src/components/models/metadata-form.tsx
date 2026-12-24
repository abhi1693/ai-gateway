import { RateEditor } from "@/components/costs/rates/rate-editor";
import { readRates } from "@/components/costs/rates/pricing";
import { Form, Button, Input, Label } from "@/ui/atoms";
import {
  useSaveModelMetadata,
  type Insight,
  type Overrides,
} from "@/lib/api/generated";
import { Panel } from "@/components/workspace/panel";
import type { Context } from "@/components/workspace/context";
import { fields } from "./specifications";

export function MetadataForm({
  ctx,
  info,
  provider,
  model,
}: Readonly<{
  ctx: Context;
  info: Insight;
  provider: string;
  model: string;
}>) {
  const save = useSaveModelMetadata({ request: ctx.options });
  const keys: Exclude<keyof Overrides, "rates">[] = info.subscription
    ? ["context", "output"]
    : ["context", "output", "input_usd", "output_usd"];
  return (
    <Panel title="Metadata overrides">
      <p>
        Enter limits in tokens and prices in USD per million tokens. Leave a
        field empty to use the source value. These settings only affect this
        provider account’s estimates, admission quotes and displayed limits.
      </p>
      <Form
        key={JSON.stringify(info.overrides)}
        onSubmit={(form) => {
          const values: Overrides = {};
          for (const k of keys) {
            const v = form.get(k);
            if (v) values[k] = Number(v);
          }
          const rates = readRates(form);
          if (rates.length) values.rates = rates;
          function saveMessage() {
            if (!Object.keys(values).length)
              return "Metadata overrides cleared.";
            return Object.keys(info.overrides).length
              ? "Metadata overrides updated."
              : "Metadata overrides added.";
          }
          void ctx.run(
            () =>
              save.mutateAsync({
                name: provider,
                data: { model, revision: ctx.data.revision, values },
              }),
            saveMessage(),
          );
        }}
      >
        {keys.map((k) => (
          <Label key={k}>
            {fields[k]}
            <Input
              name={k}
              type="number"
              min={k.endsWith("_usd") ? 0 : 1}
              step={k.endsWith("_usd") ? "any" : 1}
              defaultValue={info.overrides[k] ?? ""}
              placeholder="Automatic"
            />
          </Label>
        ))}
        {!info.subscription && (
          <RateEditor initial={info.overrides.rates ?? []} />
        )}
        <div className="actions wide">
          <Button type="submit" disabled={ctx.busy} variant="primary">
            Save metadata
          </Button>
        </div>
      </Form>
    </Panel>
  );
}
