import { KeyRound, Layers, Plug, Route, X } from "lucide-react";
import { Button, Combobox, Icon, Link, Select } from "@/ui/atoms";
import type { Targets } from "./targets";

export function TargetBar({
  data,
  busy,
  output,
  change,
}: {
  data: Targets;
  busy: boolean;
  output: string;
  change?: () => void;
}) {
  const {
    token,
    setToken,
    target,
    setTarget,
    scope,
    setScope,
    selected,
    available,
    choices,
    pending,
  } = data;
  const prompt =
    output === "speech"
      ? "Choose a speech model or alias"
      : output === "image"
        ? "Choose an image model or alias"
        : output === "video"
          ? "Choose a video model or alias"
          : "Choose a model or alias";
  function update(id: string) {
    setTarget(id);
    change?.();
  }
  const placeholder = !selected
    ? "Choose a token first"
    : pending && !choices.length
      ? "Loading targets…"
      : prompt;
  return (
    <>
      <div className="pg-target-bar">
        <div className="pg-model">
          <Combobox
            label="Target"
            disabled={busy || !selected || !choices.length}
            value={choices.some((item) => item.id === target) ? target : ""}
            choices={[
              {
                value: "",
                label: placeholder,
                disabled: true,
                icon: <Icon icon={Layers} />,
              },
              ...choices.map(({ id, is_alias }) => ({
                value: id,
                label: id,
                group: is_alias ? "Aliases" : "Provider models",
                icon: <Icon icon={is_alias ? Route : Plug} />,
              })),
            ]}
            onChange={update}
          />
        </div>
        <div className="pg-token">
          <Icon icon={KeyRound} />
          <Select
            aria-label="API token"
            title="API token"
            value={selected ? token : ""}
            disabled={busy || !available.length}
            onChange={(e) => {
              setToken(e.currentTarget.value);
              change?.();
            }}
          >
            <option value="" disabled>
              {available.length ? "Choose API token" : "No active tokens"}
            </option>
            {available.map((t) => (
              <option value={t.id} key={t.id}>
                {t.name} · {t.id.slice(0, 8)}
              </option>
            ))}
          </Select>
        </div>
      </div>
      {scope && (
        <div className="pg-scope">
          <span>Models from {scope}</span>
          <Button
            variant="quiet"
            disabled={busy}
            onClick={() => {
              setScope(undefined);
              update("");
            }}
          >
            <Icon icon={X} />
            Show all targets
          </Button>
        </div>
      )}
      {!available.length && (
        <div className="pg-scope">
          Choose an active token to apply its permissions and limits.{" "}
          <Link href="/tokens/add">Create API token</Link>
        </div>
      )}
      {!!data.error && (
        <div className="pg-scope" role="alert">
          {data.error}
        </div>
      )}
    </>
  );
}
