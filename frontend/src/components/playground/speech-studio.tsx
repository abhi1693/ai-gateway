import { useEffect, useRef, useState } from "react";
import { Button, Input, Select, Textarea } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { sendPlaygroundSpeech, type SpeechInput } from "@/lib/api/generated";
import type { Context } from "@/components/workspace/context";
import { newKey, problem } from "../inference";
import { TargetBar } from "./target-bar";
import { useTargets, type Targets } from "./targets";

export function SpeechStudio({
  ctx,
  token,
  scope,
  back,
}: {
  ctx: Context;
  token: string;
  scope?: string;
  back: () => void;
}) {
  const targets = useTargets(ctx, "speech", { token, scope });
  const [script, setScript] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <div className="playground">
      <div className="pg-top">
        <div className="pg-heading">
          <h1>Playground</h1>
          <span>Text to speech</span>
        </div>
        <Button variant="secondary" disabled={busy} onClick={back}>
          Back to chat
        </Button>
      </div>
      <section className="pg-main pg-speech">
        <TargetBar data={targets} busy={busy} output="speech" />
        <div className="pg-speech-scroll">
          <div className="pg-script">
            <Field
              label="Script"
              hint="Only this text is read aloud. Download the audio before leaving this view."
            >
              {(props) => (
                <Textarea
                  {...props}
                  rows={7}
                  value={script}
                  placeholder="Enter the words you want to hear…"
                  disabled={busy}
                  onChange={(e) => setScript(e.currentTarget.value)}
                />
              )}
            </Field>
            {targets.ready ? (
              <SpeechForm
                key={JSON.stringify([targets.token, targets.target])}
                ctx={ctx}
                targets={targets}
                script={script}
                busy={busy}
                setBusy={setBusy}
              />
            ) : (
              <p role="status">
                {targets.pending
                  ? "Checking speech options…"
                  : "Select a speech model or alias to see voices and formats."}
              </p>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}

function SpeechForm({
  ctx,
  targets,
  script,
  busy,
  setBusy,
}: {
  ctx: Context;
  targets: Targets;
  script: string;
  busy: boolean;
  setBusy: (value: boolean) => void;
}) {
  const variants = targets.speechVariants;
  const formats = [...new Set(variants.flatMap((v) => v.audio_formats))];
  const [format, setFormat] = useState<SpeechInput["response_format"]>(
    formats[0],
  );
  const matching = variants.filter((v) => v.audio_formats.includes(format));
  const voices =
    matching[0]?.voices.filter((id) =>
      matching.every((v) => v.voices.includes(id)),
    ) ?? [];
  const [preset, setPreset] = useState<string>();
  const [custom, setCustom] = useState("");
  const manual = !voices.length || preset === "";
  const voice = manual ? custom.trim() : (preset ?? voices[0]);
  const [speed, setSpeed] = useState("");
  const [instructions, setInstructions] = useState("");
  const ranges = matching.flatMap((v) =>
    v.speed_range ? [v.speed_range] : [],
  );
  const direction = matching.some((v) =>
    v.supported_parameters.includes("instructions"),
  );
  const compatible = matching.some(
    (v) =>
      (!instructions.trim() ||
        v.supported_parameters.includes("instructions")) &&
      (!speed ||
        (v.speed_range &&
          Number(speed) >= v.speed_range[0] &&
          Number(speed) <= v.speed_range[1])),
  );
  const [audio, setAudio] = useState<{ url: string; format: string }>();
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  useEffect(
    () => () => {
      if (audio) URL.revokeObjectURL(audio.url);
    },
    [audio],
  );
  const enabled = !!(voice && script.trim() && compatible && !busy);
  async function generate() {
    if (!enabled || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    try {
      const result = await sendPlaygroundSpeech(
        {
          revision: ctx.data.revision,
          token_id: targets.token,
          turn_id: newKey(),
          request: {
            model: targets.target,
            input: script,
            voice,
            response_format: format,
            ...(speed ? { speed: Number(speed) } : {}),
            ...(instructions.trim() ? { instructions } : {}),
          },
        },
        { ...ctx.options, signal: controller.signal },
      );
      if (!controller.signal.aborted)
        setAudio({ url: URL.createObjectURL(result), format });
    } catch (e) {
      if (!controller.signal.aborted) setError(problem(e));
    } finally {
      pending.current = null;
      setBusy(false);
    }
  }
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        void generate();
      }}
    >
      <div className="pg-speech-options">
        {!!voices.length && (
          <Field label="Voice">
            {(props) => (
              <Select
                {...props}
                disabled={busy}
                value={preset ?? voices[0]}
                onChange={(e) => setPreset(e.currentTarget.value)}
              >
                {voices.map((id) => (
                  <option value={id} key={id}>
                    {id}
                  </option>
                ))}
                <option value="">Custom voice ID</option>
              </Select>
            )}
          </Field>
        )}
        {manual && (
          <Field
            label="Voice ID"
            hint={
              targets.isAlias
                ? "Use a voice supported by every route for this format."
                : "Enter a voice ID from your provider."
            }
          >
            {(props) => (
              <Input
                {...props}
                disabled={busy}
                value={custom}
                maxLength={256}
                onChange={(e) => setCustom(e.currentTarget.value)}
              />
            )}
          </Field>
        )}
        <Field label="Audio format">
          {(props) => (
            <Select
              {...props}
              disabled={busy}
              value={format}
              onChange={(e) => {
                setFormat(
                  e.currentTarget.value as SpeechInput["response_format"],
                );
                setPreset(undefined);
                setSpeed("");
                setInstructions("");
              }}
            >
              {formats.map((f) => (
                <option key={f} value={f}>
                  {f.toUpperCase()}
                </option>
              ))}
            </Select>
          )}
        </Field>
        {!!ranges.length && (
          <Field
            label="Speed"
            hint={ranges.map(([lo, hi]) => lo + "–" + hi + "×").join(", ")}
          >
            {(props) => (
              <Input
                {...props}
                disabled={busy}
                type="number"
                step="any"
                placeholder="Default"
                value={speed}
                onChange={(e) => setSpeed(e.currentTarget.value)}
              />
            )}
          </Field>
        )}
      </div>
      {direction && (
        <Field label="Voice instructions">
          {(props) => (
            <Textarea
              {...props}
              disabled={busy}
              rows={2}
              value={instructions}
              placeholder="Optional tone, pacing or expression"
              onChange={(e) => setInstructions(e.currentTarget.value)}
            />
          )}
        </Field>
      )}
      {!compatible && (
        <p role="alert">
          No route supports this combination of speed and instructions.
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      <Button type="submit" disabled={!enabled}>
        {busy ? "Generating…" : "Generate speech"}
      </Button>
      {audio && (
        <div className="pg-recording">
          <audio aria-label="Generated speech" controls src={audio.url} />
          <a href={audio.url} download={"speech." + audio.format}>
            Download {audio.format.toUpperCase()}
          </a>
        </div>
      )}
    </form>
  );
}
