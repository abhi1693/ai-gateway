import { ErrorToast } from "@/ui/organisms/notifications";
import { KeyRound, Mic, Layers, Plug, Route, X } from "lucide-react";
import { Button, Icon, Link } from "@/ui/atoms";
import { Combobox, Select } from "@/ui/molecules";
import type { Targets } from "./targets";

import type { useDictation } from "./dictation";

const dictationPrefix = "/dictation/";

export function TargetBar({
  data,
  dictation,
  busy,
  output,
  change,
}: Readonly<{
  data: Targets;
  dictation?: ReturnType<typeof useDictation>["models"];
  busy: boolean;
  output: string;
  change?: () => void;
}>) {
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
  function targetPlaceholder() {
    if (!selected) return "Choose a token first";
    if (pending && !choices.length) return "Loading targets…";
    if (output === "speech") return "Choose a speech model or alias";
    if (output === "image") return "Choose an image model or alias";
    if (output === "video") return "Choose a video model or alias";
    return "Choose a model or alias";
  }
  function update(id: string) {
    if (dictation && id.startsWith(dictationPrefix)) {
      dictation.select(id.slice(dictationPrefix.length));
      return;
    }
    setTarget(id);
    change?.();
  }
  const placeholder = targetPlaceholder();
  return (
    <>
      <div className="pg-target-bar">
        <div className="pg-model">
          <Combobox
            label="Target"
            disabled={
              busy ||
              !selected ||
              (!choices.length && !dictation?.choices.length)
            }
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
              ...(dictation?.choices ?? []).map(({ id }) => ({
                value: dictationPrefix + id,
                label: id + " · Dictation",
                group: "Speech to text",
                icon: <Icon icon={Mic} />,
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
      {dictation?.selected && (
        <div className="pg-scope">
          <span>Dictation · {dictation.selected}</span>
          <Button
            variant="quiet"
            disabled={busy}
            onClick={() => dictation.select("")}
          >
            <Icon icon={X} /> Use automatic selection
          </Button>
        </div>
      )}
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
      <ErrorToast message={data.requestError} />
      {!!data.error && (
        <div className="pg-scope" role="alert">
          {data.error}
        </div>
      )}
    </>
  );
}
