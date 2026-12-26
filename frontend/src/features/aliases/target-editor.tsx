import { compareIdentifiers } from "@/lib/compare";
import { useState } from "react";
import { Plus } from "lucide-react";
import type { Catalog, WorkspaceInfo } from "@/lib/api/generated";
import { Button, Icon, Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { EditorProps } from "./controls";
import { draftRows } from "@/ui/draft-rows";
import { canNest, share } from "./graph";
import { TargetRow } from "./target-row";

export type Destinations = {
  graph: WorkspaceInfo["aliases"];
  connections: string[];
  catalog: Catalog[];
  loading: boolean;
};

export function TargetEditor({
  name,
  alias,
  change,
  ...sources
}: EditorProps & Destinations & { name: string }) {
  const [rows] = useState(draftRows);
  const [dragging, setDragging] = useState<number>();
  const {
    targets,
    strategy = "direct",
    weighted_fallbacks,
    require_primary,
  } = alias;
  const multi = strategy !== "direct";
  const failover = strategy === "failover";
  const children = Object.keys(sources.graph)
    .filter((id) => canNest(sources.graph, id, name))
    .sort(compareIdentifiers);
  function move(index: number, destination: number) {
    const next = [...targets];
    const [item] = next.splice(index, 1);
    next.splice(destination, 0, item);
    change({ targets: next });
  }
  function fallbackMode() {
    if (require_primary) return "stop";
    return weighted_fallbacks ? "weighted" : "priority";
  }
  return (
    <section className="wide alias-targets" aria-label="Targets">
      {failover && (
        <Label>
          When the primary is unavailable
          <Select
            value={fallbackMode()}
            onChange={(e) =>
              change({
                weighted_fallbacks: e.target.value === "weighted",
                require_primary: e.target.value === "stop",
              })
            }
          >
            <option value="priority">Try fallbacks in order</option>
            <option value="weighted">
              Distribute traffic by fallback weight
            </option>
            <option value="stop">Stop unless a validation check fails</option>
          </Select>
        </Label>
      )}
      {targets.map((target, index) => {
        const weighted =
          strategy === "weighted_round_robin" ||
          !!(failover && weighted_fallbacks && index > 0);
        let percentage;
        if (strategy === "round_robin")
          percentage = share(targets, target, false);
        else if (weighted)
          percentage = share(failover ? targets.slice(1) : targets, target);
        else percentage = undefined;
        return (
          <TargetRow
            {...sources}
            key={rows.key(target)}
            index={index}
            aliases={children}
            strategy={strategy}
            target={target}
            count={targets.length}
            weighted={weighted}
            percentage={percentage}
            showEffort={
              !!target.reasoning_effort ||
              (multi &&
                !alias.reasoning_effort &&
                alias.allow_reasoning !== false)
            }
            update={(patch) =>
              change({
                targets: targets.map((t, i) =>
                  i === index ? rows.replace(t, { ...t, ...patch }) : t,
                ),
              })
            }
            remove={() =>
              change({ targets: targets.filter((_, i) => i !== index) })
            }
            move={(to) => move(index, to)}
            moveFrom={(from) => move(from, index)}
            dragging={dragging}
            setDragging={setDragging}
          />
        );
      })}
      {multi && (
        <div className="alias-line">
          <Button
            id="add-target"
            disabled={targets.length >= 512}
            onClick={() => change({ targets: [...targets, {}] })}
          >
            <Icon icon={Plus} />
            {failover ? "Add fallback" : "Add target"}
          </Button>
          {failover && (
            <small>Failover stops once the client receives output.</small>
          )}
        </div>
      )}
    </section>
  );
}
