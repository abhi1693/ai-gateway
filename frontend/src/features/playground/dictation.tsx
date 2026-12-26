import { notifyError } from "@/ui/feedback";
import { useEffect, useRef, useState } from "react";
import { Mic, Square, X } from "lucide-react";
import { Button } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import {
  listPlaygroundTargets,
  type PlaygroundTarget,
  sendPlaygroundTranscription,
} from "@/lib/api/generated";
import type { Context } from "@/features/workspace/context";
import { newKey, problem, useTargetCatalog } from "./inference";
import { transcriptionAudio } from "./dictation-audio";
import { ApiError } from "@/lib/api/request";
import type { Targets } from "./targets";

const formats = [
  ["audio/webm", "webm"],
  ["audio/mp4", "m4a"],
  ["audio/ogg", "ogg"],
] as const;
type RecordingFormat = (typeof formats)[number];
const limit = 5 * 1024 ** 2;

function recordingFormat() {
  if (
    !window.isSecureContext ||
    !navigator.mediaDevices?.getUserMedia ||
    typeof MediaRecorder === "undefined"
  )
    return;
  return formats.find(([mime]) => MediaRecorder.isTypeSupported(mime));
}

function dictationModel(
  rows: PlaygroundTarget[],
  targets: Targets,
  selected?: string,
) {
  if (selected) return rows.find((row) => row.id === selected)?.id;
  const account = targets.choices.find(
    (item) => item.id === targets.target && !item.is_alias,
  )?.owned_by;
  return (
    rows.find((row) => row.id === targets.target) ??
    rows.find((row) => row.is_alias) ??
    rows.find((row) => row.owned_by === account) ??
    rows[0]
  )?.id;
}

function dictationError(e: unknown, attempt: string) {
  if (attempt && e instanceof ApiError && e.status === 400)
    return (
      attempt +
      " — " +
      e.message +
      " Try a short WAV clip or another dictation model."
    );
  if (e instanceof DOMException)
    return "Dictation failed (" + e.name + "). Try again.";
  return e instanceof Error ? e.message : problem(e);
}

function release(stream: MediaStream) {
  for (const track of stream.getTracks()) track.stop();
}

async function microphone() {
  try {
    return await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
    switch (error.name) {
      case "NotFoundError":
      case "OverconstrainedError":
        throw new Error(
          "No microphone found. Connect a microphone to this computer or VM, then try again.",
        );
      case "NotAllowedError":
        throw new Error(
          "Microphone access was denied. Allow microphone access in this site’s settings and your system privacy settings, then try again.",
        );
      case "SecurityError":
        throw new Error(
          "Microphone access is disabled for this page. Check your browser or site policy.",
        );
      case "NotReadableError":
      case "AbortError":
        throw new Error(
          "The microphone could not start. Check the selected input device, close other apps using it and try again.",
        );
      default:
        throw new Error(
          "Microphone access failed (" +
            error.name +
            "). Try reconnecting your input device.",
        );
    }
  }
}

async function record(
  format: RecordingFormat,
  signal: AbortSignal,
  ready: (recorder: MediaRecorder) => void,
) {
  const [mimeType, extension] = format;
  const stream = await microphone();
  try {
    signal.throwIfAborted();
    const recorder = new MediaRecorder(stream, {
      mimeType,
      audioBitsPerSecond: 64000,
    });
    const chunks: Blob[] = [];
    let size = 0;
    return await new Promise<File>((resolve, reject) => {
      const stop = () => {
        if (recorder.state === "recording") recorder.stop();
      };
      signal.addEventListener("abort", stop, { once: true });
      recorder.ondataavailable = ({ data }) => {
        chunks.push(data);
        size += data.size;
        if (size >= limit - 65536) stop();
      };
      recorder.onerror = () =>
        reject(new Error("Recording failed. Check your microphone."));
      recorder.onstop = () => {
        signal.removeEventListener("abort", stop);
        if (!size || size > limit)
          reject(new Error("Try again with a recording under 5 MiB."));
        else
          resolve(
            new File(chunks, "recording." + extension, { type: mimeType }),
          );
      };
      recorder.start(500);
      ready(recorder);
    });
  } finally {
    release(stream);
  }
}

export function useDictation(
  ctx: Context,
  targets: Targets,
  disabled: boolean,
  append: (text: string) => void,
) {
  const picker = useRef<HTMLInputElement>(null);
  const [clip, setClip] = useState<File>();
  const pending = useRef<AbortController | null>(null);
  const [recorder, setRecorder] = useState<MediaRecorder>();
  const [status, setStatus] = useState("");

  const [seconds, setSeconds] = useState(0);
  const token = targets.token;
  const { scope } = targets;
  const catalog = useTargetCatalog(ctx, token, "transcription", scope);
  const [preference, setPreference] = useState<{
    token: string;
    scope?: string;
    id: string;
  }>();
  const selected =
    preference && preference.token === token && preference.scope === scope
      ? preference.id
      : undefined;
  const active = !!status || !!clip;
  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => {
    if (!recorder) return;
    const start = Date.now();
    const timer = setInterval(
      () => setSeconds(Math.floor((Date.now() - start) / 1000)),
      500,
    );
    return () => clearInterval(timer);
  }, [recorder]);

  function cancel() {
    setClip(undefined);
    pending.current?.abort();
    pending.current = null;
    setStatus("");
    setRecorder(undefined);
  }
  async function getClip(
    input: File | RecordingFormat,
    signal: AbortSignal,
    model: string,
  ) {
    if (input instanceof File) return input;
    setStatus("Waiting for microphone access…");
    return record(input, signal, (device) => {
      setRecorder(device);
      setSeconds(0);
      setStatus("Recording · " + model);
    });
  }

  async function start(input: File | RecordingFormat) {
    if (pending.current || disabled) return;
    setClip(undefined);

    const controller = new AbortController();
    pending.current = controller;
    const { signal } = controller;
    const options = { ...ctx.options, signal };
    let attempt = "";
    const params = { token_id: token, revision: ctx.data.revision };
    try {
      setStatus("Checking transcription models…");
      const rows = await listPlaygroundTargets(
        {
          ...params,
          transcription: true,
          ...(targets.scope ? { source: targets.scope } : {}),
        },
        options,
      );
      if (signal.aborted) return;
      const model = dictationModel(rows, targets, selected);
      if (!model) {
        notifyError(
          selected
            ? "Selected dictation model unavailable. Choose another or use automatic selection."
            : "No transcription model or alias is available for this token and scope.",
        );
        return;
      }
      const clipFile = await getClip(input, signal, model);
      if (signal.aborted) return;
      setRecorder(undefined);
      setStatus("Transcribing…");
      const file = await transcriptionAudio(clipFile, limit);
      if (signal.aborted) return;
      attempt = model + " (" + (file.type || "audio") + ")";
      const result = await sendPlaygroundTranscription(
        { file, model },
        { ...params, turn_id: newKey() },
        options,
      );
      if (signal.aborted) return;
      if (result.text.trim()) append(result.text.trim());
      else notifyError("No speech detected. Try again.");
    } catch (e) {
      if (!signal.aborted) notifyError(dictationError(e, attempt));
    } finally {
      if (!signal.aborted) {
        pending.current = null;
        setStatus("");
        setRecorder(undefined);
      }
    }
  }
  return {
    active,
    models: {
      choices: catalog.data ?? [],
      selected,
      select: (id: string) =>
        setPreference(id ? { token, scope, id } : undefined),
    },
    control: (
      <>
        <input
          ref={picker}
          hidden
          type="file"
          accept="audio/*"
          capture="user"
          aria-label="Audio for dictation"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (!file) return;
            if (!file.size || file.size > limit) {
              notifyError("Choose a non-empty audio clip up to 5 MiB.");
              return;
            }
            setClip(file);
          }}
        />
        <IconButton
          className="pg-mic"
          label={recorder ? "Stop and transcribe" : "Dictate prompt"}
          icon={recorder ? Square : Mic}
          variant={recorder ? "danger" : "quiet"}
          disabled={disabled || !targets.selected || (!recorder && active)}
          onClick={() => {
            if (recorder) {
              if (recorder.state === "recording") recorder.stop();
              return;
            }
            const format = recordingFormat();
            // Open synchronously while the browser still has the user's click.
            if (!format) picker.current?.click();
            else void start(format);
          }}
        />
      </>
    ),
    notice: active && (
      <div className="pg-notice pg-dictation">
        {clip ? (
          <>
            <span>
              {clip.name} ·{" "}
              {window.isSecureContext
                ? "Direct recording isn’t available in this browser."
                : "HTTP sends audio unencrypted. Use HTTPS for private audio and direct recording."}
            </span>
            <Button onClick={() => void start(clip)}>Transcribe</Button>
          </>
        ) : (
          <output>{status}</output>
        )}
        {recorder && (
          <time>
            {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}
          </time>
        )}
        <IconButton
          label="Cancel dictation"
          icon={X}
          variant="quiet"
          onClick={cancel}
        />
      </div>
    ),
  };
}
