import { ArrowDown, ArrowUp, GripVertical, Trash2 } from "lucide-react";
import type { AliasStrategy, AliasTarget } from "@/lib/api/generated";
import { Fieldset, Icon, Input, Label, Link } from "@/ui/atoms";
import { IconButton, Select } from "@/ui/molecules";
import { Checkbox } from "@/ui/molecules/fields";
import { Effort } from "./effort";
import { modelsFor, role } from "./graph";
import { allowsCatalog, strategies } from "./strategies";
import type { Destinations } from "./target-editor";

// Catalog entries cannot start with a slash. A model named "*" remains selectable.
const allModels = "/catalog";

type Props = Destinations & {
  index: number;
  count: number;
  strategy: AliasStrategy;
  target: AliasTarget;
  aliases: string[];
  percentage?: string;
  weighted: boolean;
  showEffort: boolean;
  update: (patch: AliasTarget) => void;
  remove: () => void;
  move: (destination: number) => void;
  moveFrom: (source: number) => void;
  dragging?: number;
  setDragging: (index?: number) => void;
};

function destination(
  target: AliasTarget,
  connections: string[],
  aliases: string[],
) {
  if (target.alias)
    return {
      selected: "alias:" + target.alias,
      unavailable: !aliases.includes(target.alias),
    };
  if (target.connection)
    return {
      selected: "account:" + target.connection,
      unavailable: !connections.includes(target.connection),
    };
  return { selected: "", unavailable: false };
}

export function TargetRow({
  graph,
  connections,
  catalog,
  loading,
  aliases,
  index: i,
  count,
  strategy,
  target: t,
  percentage,
  weighted,
  showEffort,
  update,
  remove,
  move,
  moveFrom,
  dragging,
  setDragging,
}: Props) {
  const child = !!t.alias;
  const { selected, unavailable } = destination(t, connections, aliases);
  const models = modelsFor([{ ...t, model: null }], graph, catalog);
  const pin =
    t.catalog && allowsCatalog(strategy) ? allModels : (t.model ?? "");
  const active = t.enabled !== false;
  const simple = strategy === "direct" && count === 1 && active;
  const label = role(strategy, i);
  const account = catalog.find((c) => c.source.split("/")[1] === t.connection);
  const stale = !!t.model && !loading && !models.includes(t.model);
  const catalogAllowed = allowsCatalog(strategy) && !child;
  const renderAvailability = () => {
    if (stale)
      return (
        <output className="status-small">
          This model is unavailable in the current catalog. Select another model
          or restore access.
        </output>
      );
    return account?.error ? (
      <output className="status-small">
        This account’s catalog could not load. Check the provider account before
        choosing a model.
      </output>
    ) : (
      child && t.alias && (
        <small>
          <Link href={"/aliases/" + t.alias}>View {t.alias}</Link> ·{" "}
          {graph[t.alias]?.enabled === false
            ? "Disabled"
            : strategies[graph[t.alias]?.strategy ?? "direct"]}
        </small>
      )
    );
  };
  const modelPlaceholder = () => {
    if (child) return "Use alias selection";
    if (!selected) return "Choose an account first";
    if (loading) return "Loading models…";
    return models.length ? "Choose a model" : "No enabled models";
  };
  return (
    <Fieldset
      className={simple ? "alias-target alias-single" : "alias-target"}
      aria-label={label}
      onDragOver={(e) => {
        if (dragging !== undefined) e.preventDefault();
      }}
      onDrop={(e) => {
        if (dragging !== undefined) {
          e.preventDefault();
          moveFrom(dragging);
          setDragging(undefined);
        }
      }}
    >
      {!simple && (
        <div className="alias-line">
          <div className="alias-position">
            {count > 1 && (
              <span
                className="alias-grip"
                aria-hidden
                draggable
                onDragStart={(e) => {
                  e.dataTransfer.effectAllowed = "move";
                  e.dataTransfer.setData("text/plain", String(i));
                  setDragging(i);
                }}
                onDragEnd={() => setDragging(undefined)}
              >
                <Icon icon={GripVertical} />
              </span>
            )}
            <strong>{label}</strong>
            {percentage && <span className="alias-share">{percentage}</span>}
          </div>
          <div className="alias-actions">
            <Checkbox
              id={"enabled-" + i}
              checked={active}
              onChange={(e) => update({ enabled: e.target.checked })}
            >
              {" "}
              Enabled
            </Checkbox>
            {count > 1 && (
              <>
                <IconButton
                  variant="quiet"
                  icon={ArrowUp}
                  label={"Move " + label + " up"}
                  disabled={!i}
                  onClick={() => move(i - 1)}
                />
                <IconButton
                  variant="quiet"
                  icon={ArrowDown}
                  label={"Move " + label + " down"}
                  disabled={i === count - 1}
                  onClick={() => move(i + 1)}
                />
                <IconButton
                  variant="quiet"
                  icon={Trash2}
                  label={"Remove " + label}
                  onClick={remove}
                />
              </>
            )}
          </div>
        </div>
      )}
      <div className="alias-fields alias-destination">
        <Label>
          Account or alias
          <Select
            required
            id={"account-" + i}
            value={selected}
            aria-label={label + " account or alias"}
            onChange={(e) => {
              const [kind, id] = e.target.value.split(":");
              update({
                connection: kind === "account" ? id : null,
                alias: kind === "alias" ? id : null,
                model: null,
                catalog: false,
                reasoning_effort: null,
              });
            }}
          >
            <option value="" disabled>
              Choose an account or alias
            </option>
            <optgroup label="Provider accounts">
              {connections.map((c) => (
                <option key={c} value={"account:" + c}>
                  {c}
                </option>
              ))}
            </optgroup>
            {!!aliases.length && (
              <optgroup label="Aliases">
                {aliases.map((n) => (
                  <option key={n} value={"alias:" + n}>
                    {n} · Alias
                    {graph[n].enabled === false ? " (disabled)" : ""}
                  </option>
                ))}
              </optgroup>
            )}
            {unavailable && (
              <option disabled value={selected}>
                {t.alias ?? t.connection} · Unavailable
              </option>
            )}
          </Select>
        </Label>
        <Label>
          {child ? "Model filter" : "Model"}
          <Select
            id={"model-" + i}
            value={pin}
            required={!child || stale}
            disabled={!selected || (loading && !models.length && !pin)}
            aria-label={label + (child ? " model filter" : " model")}
            onChange={(e) =>
              update({
                model:
                  e.target.value === allModels ? null : e.target.value || null,
                catalog: e.target.value === allModels,
                reasoning_effort: null,
              })
            }
          >
            <option value="" disabled={!child}>
              {modelPlaceholder()}
            </option>
            {catalogAllowed && (
              <option value={allModels}>All eligible models</option>
            )}
            {t.model && !models.includes(t.model) && (
              <option value={pin} disabled>
                {pin}
                {loading ? "" : " · Unavailable"}
              </option>
            )}
            {models.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </Select>
        </Label>
        {showEffort && (
          <Effort
            id={"effort-" + i}
            label="Reasoning effort"
            value={t.reasoning_effort}
            levels={
              account && t.model
                ? (account.insights?.[t.model]?.reasoning_efforts ?? undefined)
                : undefined
            }
            change={(reasoning_effort) => update({ reasoning_effort })}
          />
        )}
        {weighted && (
          <Label>
            Weight
            <Input
              required
              type="number"
              min={1}
              max={10000}
              step={1}
              id={"weight-" + i}
              value={t.weight === 0 ? "" : (t.weight ?? 1)}
              onChange={(e) => update({ weight: Number(e.target.value) })}
            />
          </Label>
        )}
      </div>
      {renderAvailability()}
    </Fieldset>
  );
}
