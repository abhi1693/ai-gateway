import { Input, Label } from "@/ui/atoms";
import type { Weights } from "@/lib/api/generated";
import type { EditorProps } from "./controls";
import { balanced } from "./policy";

export function ScoreWeights({ alias, change }: Readonly<EditorProps>) {
  const weights = alias.weights ?? balanced;
  const total = Object.values(weights).reduce((a, b) => a + b, 0);
  return (
    <section className="alias-card">
      <div className="alias-line">
        <h2>Score weights</h2>
        <strong className={total === 100 ? "alias-share" : "danger"}>
          {total} / 100%
        </strong>
      </div>
      <div className="alias-fields">
        {(Object.keys(balanced) as (keyof Weights)[]).map((k) => (
          <Label key={k}>
            {k[0].toUpperCase() + k.slice(1)} (%)
            <Input
              id={"score-" + k}
              type="number"
              min={0}
              max={100}
              required
              defaultValue={weights[k]}
              onChange={(e) =>
                change({ weights: { ...weights, [k]: Number(e.target.value) } })
              }
            />
          </Label>
        ))}
      </div>
    </section>
  );
}
