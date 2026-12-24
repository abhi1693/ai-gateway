import { notifyError } from "@/components/notifications";
import { useEffect, useRef, useState } from "react";
import { ArrowLeft, AudioLines, Download } from "lucide-react";
import { Button, Icon, Input, Select, Textarea } from "@/ui/atoms";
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
}: Readonly<{
  ctx: Context;
  token: string;
  scope?: string;
  back: () => void;
}>) {
  const targets = useTargets(ctx, "speech", { token, scope });
  const [script, setScript] = useState("");
  const [busy, setBusy] = useState(false);
  const editor = (
    <Field
      label="Script"
      hint={
        script.length === 1
          ? "1 character"
          : script.length.toLocaleString() + " characters"
      }
    >
      {(props) => (
        <Textarea
          {...props}
          rows={6}
          value={script}
          placeholder="Enter the words you want to hear…"
          disabled={busy}
          onChange={(e) => setScript(e.currentTarget.value)}
        />
      )}
    </Field>
  );
  return (
    <div className="playground">
      <div className="pg-top">
        <div className="pg-heading">
          <h1>Playground</h1>
          <span title="Text to speech">Text to speech</span>
        </div>
        <Button variant="secondary" disabled={busy} onClick={back}>
          <Icon icon={ArrowLeft} />
          Back to chat
        </Button>
      </div>
      <section className="pg-main pg-speech">
        <TargetBar data={targets} busy={busy} output="speech" />
        <div className="pg-speech-scroll">
          <div className="pg-script">
            {targets.ready ? (
              <SpeechForm
                key={JSON.stringify([targets.token, targets.target])}
                editor={editor}
                ctx={ctx}
                targets={targets}
                script={script}
                busy={busy}
                setBusy={setBusy}
              />
            ) : (
              <>
                {editor}
                <p role="status">
                  {targets.pending
                    ? "Checking speech options…"
                    : "Select a speech model or alias to see voices and formats."}
                </p>
              </>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}

function SpeechForm({
  editor,
  ctx,
  targets,
  script,
  busy,
  setBusy,
}: Readonly<{
  ctx: Context;
  targets: Targets;
  script: string;
  busy: boolean;
  editor: React.ReactNode;
  setBusy: (value: boolean) => void;
}>) {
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
  const [audio, setAudio] = useState<{
    url: string;
    script: string;
    format: string;
    voice: string;
    speed: string;
  }>();

  const player = useRef<HTMLAudioElement>(null);
  const [manualPlay, setManualPlay] = useState(false);
  const recording = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!audio || !player.current) return;
    recording.current?.scrollIntoView({ block: "nearest" });
    let active = true;
    void player.current.play().catch(() => {
      if (active) setManualPlay(true);
    });
    return () => {
      active = false;
    };
  }, [audio]);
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
    player.current?.pause();
    setManualPlay(false);
    setBusy(true);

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
        setAudio({
          url: URL.createObjectURL(result),
          format,
          voice,
          speed,
          script,
        });
    } catch (e) {
      if (!controller.signal.aborted) notifyError(problem(e));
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
      <div className="pg-speech-text">
        {editor}{" "}
        {direction && (
          <Field label="Voice instructions (optional)">
            {(props) => (
              <Textarea
                {...props}
                disabled={busy}
                rows={2}
                value={instructions}
                placeholder="Try “Speak slowly in a warm, conversational tone.”"
                onChange={(e) => setInstructions(e.currentTarget.value)}
              />
            )}
          </Field>
        )}
      </div>
      <div className="pg-speech-settings">
        <div className="pg-speech-options">
          {!!voices.length && (
            <Field label="Voice" className="pg-voice">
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
              className="pg-voice"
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
        {!compatible && (
          <p role="alert">
            No route supports this combination of speed and instructions.
          </p>
        )}

        <Button variant="primary" type="submit" disabled={!enabled}>
          <Icon icon={AudioLines} />
          {busy ? "Generating…" : "Generate and play"}
        </Button>
      </div>
      {audio && (
        <div className="pg-recording" ref={recording}>
          <div role="status">
            <strong>Latest recording</strong>
            <small>
              {audio.voice} · {audio.format.toUpperCase()}
              {audio.speed ? " · " + audio.speed + "×" : ""}
            </small>
          </div>
          <audio
            ref={player}
            onPlay={() => setManualPlay(false)}
            aria-label="Generated speech"
            controls
            src={audio.url}
            onLoadedMetadata={({ currentTarget }) => {
              const track = currentTarget.querySelector("track");
              const duration = currentTarget.duration;
              if (!track || !Number.isFinite(duration) || duration <= 0) return;
              // Providers return the recording without word timings.
              track.src = captionSource(audio.script, duration);
              track.track.mode = "hidden";
            }}
          >
            <track key={audio.url} kind="captions" label="Recording script" />
          </audio>
          <a href={audio.url} download={"speech." + audio.format}>
            <Icon icon={Download} />
            Download {audio.format.toUpperCase()}
          </a>
          <details>
            <summary>Recording script</summary>
            <p>{audio.script}</p>
          </details>
          <small aria-live="polite">
            {manualPlay && "Playback didn’t start. Press Play to listen. "}
            Download before changing targets or leaving this view.
          </small>
        </div>
      )}
    </form>
  );
}

// Providers supply one script for the entire recording.
function captionSource(script: string, duration: number) {
  const ms = Math.ceil(duration * 1000);
  const time = [
    Math.floor(ms / 3600000),
    Math.floor(ms / 60000) % 60,
    Math.floor(ms / 1000) % 60,
  ]
    .map((part) => String(part).padStart(2, "0"))
    .join(":");
  const end = time + "." + String(ms % 1000).padStart(3, "0");
  const text = script
    .trim()
    .replace(/\s+/g, " ")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;");
  return (
    "data:text/vtt;charset=utf-8," +
    encodeURIComponent(`WEBVTT\n\n00:00:00.000 --> ${end}\n${text}\n\n`)
  );
}
