import { ErrorToast } from "@/ui/organisms/notifications";
import {
  useState,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useLayoutEffect,
} from "react";
import { Braces, PanelRight, Settings2, SquarePen, X } from "lucide-react";
import { Button, Icon, Link } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import type { ChatDetail } from "@/lib/api/generated";
import type { Context } from "@/features/workspace/context";
import { savedPhoto } from "@/features/media/image-inputs";
import { media, suggestedOutput } from "@/features/media/formats";
import {
  chatURL,
  savedOptions,
  regenerate,
  messageProblem,
  record,
  resultLines,
  type Line,
  type Options,
} from "./model";
import type { Start } from "./start";
import { History } from "./history";
import { Turns } from "./turns";
import { Thread } from "./thread/thread";
import { Inspector } from "./inspector/inspector";
import { Metrics } from "./inspector/metrics";
import type { Tab } from "./inspector/options";
import { useTargets } from "./targets";
import { TargetBar } from "./target-bar";
import { useInputs, type MediaProps } from "./files/inputs";
import { FileSettings } from "./files/file-settings";
import { SearchControls } from "./files/search-controls";
import { OutputControls } from "./files/output-controls";
import { Suggestions } from "./files/suggestions";
import { outgoing, repeatsTurn } from "./request";
import { useConversation } from "./conversation";
import { useDictation } from "./dictation";
import { SpeechStudio } from "./speech-studio";
import { Welcome } from "./welcome";

function focusPrompt() {
  document.querySelector<HTMLTextAreaElement>(".pg-input")?.focus();
}

function failedTurn(value: ChatDetail | null) {
  return !!value && value.status !== "completed" && value.status !== "running";
}

function TurnDetails({
  value,
  modified,
  retry,
}: Readonly<{
  value: ChatDetail;
  modified: boolean;
  retry?: () => void;
}>) {
  const sent = record(value.request.image);
  return (
    <>
      {!!sent.mask && (
        <small className="pg-mask">
          Edit mask · mask.png
          {!!sent.preserve_unmasked && <span>Unmasked pixels preserved</span>}
        </small>
      )}
      {failedTurn(value) && (
        <div className="pg-notice">
          <span role="alert">
            {value.status === "cancelled"
              ? "Generation stopped."
              : messageProblem(value.response) ||
                "This turn was " +
                  value.status +
                  ". Check the trace before retrying."}
          </span>
          {retry && <Button onClick={retry}>Retry</Button>}
        </div>
      )}
      <div className="pg-foot">
        <Turns value={value} />
        <Metrics value={value} />
      </div>
      {value.number < value.chat.turns && (
        <small>
          This is an earlier turn. Sending adds a new turn and keeps later
          versions.
        </small>
      )}
      {modified && (
        <div className="pg-notice">
          Editing context for your next request.
          <Link href={chatURL(value.chat.id, value.number)}>Discard edits</Link>
        </div>
      )}
    </>
  );
}

function FileWarnings({
  inputs,
  output,
  mediaForm,
}: Readonly<{
  inputs: MediaProps["inputs"];
  output: Options["output"];
  mediaForm: boolean;
}>) {
  return (
    <>
      {" "}
      {inputs.error && (!mediaForm || output !== "image") && (
        <div className="pg-notice">
          <span role="alert">{inputs.error}</span>
          <IconButton
            label="Dismiss file error"
            icon={X}
            variant="quiet"
            onClick={() => inputs.report("")}
          />
        </div>
      )}
      {inputs.conflict && (
        <div className="pg-notice">
          <span role="alert">{inputs.conflict}</span>
          {output !== "image" &&
            (inputs.photos.source || inputs.photos.references.length > 0) && (
              <Button onClick={() => inputs.reset()}>Remove images</Button>
            )}
        </div>
      )}
    </>
  );
}

export function Studio({
  ctx,
  initial,
}: Readonly<{ ctx: Context; initial: Start }>) {
  const [lines, setLines] = useState<Line[]>(() =>
    initial.chat ? resultLines(initial.chat) : (initial.messages ?? []),
  );
  const [speechMode, setSpeechMode] = useState(false);
  const [draft, setDraft] = useState(initial.draft ?? "");
  const [opts, setOpts] = useState(initial.options);
  const [raw, setRaw] = useState<string | null>(null);
  const [panel, setPanel] = useState(
    () => matchMedia("(min-width: 1320px)").matches,
  );
  useEffect(() => {
    const small = matchMedia("(max-width: 1100px)");
    function resized() {
      if (small.matches) setPanel(false);
    }
    small.addEventListener("change", resized);
    return () => small.removeEventListener("change", resized);
  }, []);
  const [tab, setTab] = useState<Tab>("Settings");
  const [focus, setFocus] = useState<string>();
  const [modified, setModified] = useState(false);
  const [settingsChanged, setSettingsChanged] = useState(false);
  const [showSettings, setShowSettings] = useState(!initial.chat);
  const targets = useTargets(ctx, opts.output, initial);
  const inputs = useInputs(targets, opts, initial.source);
  function open(section: Tab) {
    setTab(section);
    setPanel(true);
  }
  const onSaved = useCallback(
    (saved: ChatDetail) => {
      if (raw !== null) setOpts(savedOptions(saved.request));
      setSettingsChanged(false);
      setLines(resultLines(saved));
      setDraft("");
      setRaw(null);
      setModified(false);
      setShowSettings(false);
      inputs.reset();
    },
    [inputs.reset, raw],
  );
  const chat = useConversation(ctx, initial.chat ?? null, onSaved);
  const { value, clearValidation } = chat;
  const focusAfterDictation = useRef(false);
  const mic = useDictation(
    ctx,
    targets,
    chat.busy || inputs.reading,
    (text) => {
      chat.clear();
      setDraft(
        (previous) =>
          previous + (previous && !/\s$/.test(previous) ? " " : "") + text,
      );
      focusAfterDictation.current = true;
    },
  );
  const busy = chat.busy || mic.active;
  // A frame can run before React commits the transcript and enables the prompt.
  useLayoutEffect(() => {
    if (!busy && focusAfterDictation.current) {
      focusAfterDictation.current = false;
      focusPrompt();
    }
  }, [busy, draft]);
  useEffect(() => {
    clearValidation(null);
  }, [clearValidation, inputs.files, inputs.photos]);
  const { token } = targets;
  const sending = !!chat.live;
  const advanced = raw !== null;
  const native = Object.hasOwn(media, opts.output);
  const lastFormat = useMemo(
    () => (value ? savedOptions(value.request).output : undefined),
    [value],
  );
  const independent =
    !!lastFormat &&
    (inputs.requiresPrompt || Object.hasOwn(media, lastFormat)) &&
    !modified;
  const mediaForm = !advanced && !sending && native && (showSettings || !value);
  const isDirty =
    modified ||
    !!draft ||
    !!inputs.files.length ||
    !!inputs.photos.source ||
    !!inputs.photos.references.length ||
    advanced;
  function changed() {
    chat.clear();
  }
  function update(patch: Partial<Options>) {
    if (patch.output === "speech") return setSpeechMode(true);
    changed();
    setSettingsChanged(true);
    setOpts((old) => ({ ...old, ...patch }));
    if (patch.output) setShowSettings(true);
  }
  function compose(text: string) {
    changed();
    setDraft(text);
  }
  function change(next: Line[]) {
    changed();
    setLines(next);
    setModified(true);
  }
  function updateRaw(next: string | null) {
    changed();
    setRaw(next);
  }
  function edit(m: Line) {
    if (m.role === "user" && !m.parts?.length && !draft && !native) {
      change(lines.slice(0, lines.indexOf(m)));
      compose(m.text);
      focusPrompt();
    } else if (native && value) {
      updateRaw(JSON.stringify(value.request, null, 2));
      open("Request");
    } else {
      setFocus(m.id);
      open("Messages");
    }
  }
  async function editImage(file: NonNullable<Line["files"]>[number]) {
    try {
      inputs.setReading(true);
      const photo = await savedPhoto(file.filename, file.url);
      inputs.reset(photo);
      compose("");
      updateRaw(null);
      update({ output: "image", image: {}, search: false });
      setShowSettings(true);
    } catch (e) {
      chat.report((e as Error).message);
    } finally {
      inputs.setReading(false);
    }
  }
  function submission() {
    const latest = lines.at(-1);
    const { request: followUp, issue } = outgoing(
      targets,
      independent ? [] : lines,
      draft,
      opts,
      inputs,
      raw,
    );
    const canRepeat =
      value?.status === "completed" &&
      value.token_id === token &&
      value.request.model === targets.target &&
      (["MISS", "HIT", "REFRESH"].includes(value.cache?.status ?? "") ||
        value.cache?.reason === "request") &&
      !advanced &&
      !modified &&
      !settingsChanged &&
      !independent &&
      !inputs.files.length &&
      !inputs.reading;
    const repeating =
      canRepeat && !!draft && !!followUp && repeatsTurn(value, followUp);
    const request = repeating ? value.request : followUp;
    const ready =
      !!request &&
      targets.ready &&
      !busy &&
      !issue &&
      (advanced || inputs.ready);
    const hasMessage =
      advanced ||
      !!draft.trim() ||
      (modified &&
        latest?.role === "user" &&
        !!latest.text.trim() &&
        !inputs.parts.length);
    const canValidate = ready && hasMessage;
    const canSend =
      canValidate &&
      !(
        !opts.responses &&
        opts.output === "auto" &&
        !advanced &&
        suggestedOutput(draft) === "video"
      );
    return {
      request,
      issue,
      canValidate,
      canSend,
      repeat: canRepeat ? () => chat.run(token, value.request) : undefined,
      alternative:
        repeating && canSend
          ? { number: value.number, send: () => chat.run(token, followUp) }
          : undefined,
    };
  }
  const { request, issue, canValidate, canSend, repeat, alternative } =
    submission();
  function submit() {
    if (canSend && request) chat.run(token, request);
  }
  function validate() {
    if (canValidate && request) chat.run(token, request, "validate");
  }
  function retryAllowed() {
    const budgetBlocked = ["cost_unbounded", "cost_budget_exhausted"].includes(
      String(record(value?.response?.error).code),
    );
    return (
      (!budgetBlocked || settingsChanged) &&
      !!value &&
      !isDirty &&
      !busy &&
      targets.ready &&
      !inputs.reading &&
      lastFormat === opts.output &&
      !!request &&
      !issue &&
      !inputs.error
    );
  }
  const ableToRetry = retryAllowed();
  function retry() {
    if (!ableToRetry || !request || !value) return;
    chat.run(
      token,
      regenerate(value.request, request, settingsChanged),
      "retry",
    );
  }
  function messageActions() {
    return {
      edit: advanced ? undefined : edit,
      retry: ableToRetry && !failedTurn(value) ? retry : undefined,
      repeat: ableToRetry ? repeat : undefined,
      editImage: !isDirty && !inputs.reading ? editImage : undefined,
    };
  }
  const displayed = chat.live ?? lines;
  const mediaProps = { inputs, opts, targets, update, busy };
  if (speechMode)
    return (
      <SpeechStudio
        ctx={ctx}
        token={targets.token}
        scope={targets.scope}
        back={() => setSpeechMode(false)}
      />
    );
  const headerTitle = value?.chat.title;
  const empty =
    !displayed.length && !mediaForm && !initial.from && !sending && !advanced;
  function generationStatus() {
    if (sending && !chat.streaming) return "Generating…";
    if (value?.status === "running")
      return value.request.background
        ? "Running in background · Reopen this chat anytime."
        : "Waiting for this turn to finish…";
    return "";
  }
  return (
    <div className="playground">
      <div className="pg-top">
        <div className="pg-heading">
          <h1>Playground</h1>
          <span title={headerTitle}>{headerTitle ?? "New chat"}</span>
        </div>
        <div className="pg-tools">
          <History
            ctx={ctx}
            busy={sending}
            current={value?.chat.id}
            onRename={chat.rename}
          />
          <Link
            variant="secondary"
            className="pg-new"
            href="/playground"
            title="New chat"
            aria-label="New chat"
          >
            <Icon icon={SquarePen} />
            <span>New chat</span>
          </Link>
          <IconButton
            label="Toggle inspector"
            icon={PanelRight}
            variant="quiet"
            aria-expanded={panel}
            onClick={() => setPanel(!panel)}
          />
        </div>
      </div>
      <div className={"pg-body" + (panel ? " pg-open" : "")}>
        <section className="pg-main">
          <TargetBar
            data={targets}
            dictation={mic.models}
            output={opts.output}
            change={changed}
            busy={busy}
          />
          <Thread
            lines={displayed}
            busy={busy}
            stop={chat.stop}
            canSend={canSend}
            submit={submit}
            draft={draft}
            onDraft={compose}
            rawMode={advanced}
            placeholder={
              opts.output === "image"
                ? "Describe your image or edit…"
                : "Message the selected model…"
            }
            working={generationStatus()}
            actions={messageActions()}
            empty={empty ? <Welcome prompt={compose} open={open} /> : null}
            footer={
              <>
                {!value && initial.from && (
                  <p className="pg-notice">
                    <Link href={"/jobs/" + initial.from.id}>
                      Job {initial.from.id.slice(0, 8)}
                    </Link>{" "}
                    {initial.origin}
                  </p>
                )}
                {value && !sending && (
                  <TurnDetails
                    value={value}
                    modified={modified}

                    retry={ableToRetry ? retry : undefined}
                  />
                )}
                {mediaForm && <FileSettings {...mediaProps} />}
              </>
            }
            before={
              <>
                {advanced && (
                  <div className="pg-notice">
                    <Button variant="quiet" onClick={() => open("Request")}>
                      <Icon icon={Braces} />
                      Edit JSON request
                    </Button>
                    <Button variant="quiet" onClick={() => updateRaw(null)}>
                      Back to composer
                    </Button>
                  </div>
                )}
                {!advanced && !sending && (
                  <>
                    {alternative && (
                      <div className="pg-notice">
                        <output>
                          Send repeats turn {alternative.number} with its
                          original context.
                        </output>
                        <Button onClick={alternative.send}>
                          Send as follow-up
                        </Button>
                      </div>
                    )}
                    {independent && (
                      <small className="pg-guidance">
                        Only the new prompt and its files will be sent for this
                        turn.
                      </small>
                    )}
                    {!mediaForm && native && (
                      <Button
                        variant="quiet"
                        className="pg-media-toggle"
                        onClick={() => setShowSettings(true)}
                      >
                        <Icon icon={Settings2} />
                        Output settings
                      </Button>
                    )}
                    {opts.responses ? (
                      <Button variant="quiet" onClick={() => open("Settings")}>
                        Responses{opts.background ? " · Background" : ""}
                        {opts.schema ? " · JSON schema" : ""}
                      </Button>
                    ) : (
                      <>
                        <SearchControls {...mediaProps} />
                        <Suggestions {...mediaProps} draft={draft} />
                      </>
                    )}
                    <FileWarnings
                      inputs={inputs}
                      output={opts.output}
                      mediaForm={mediaForm}
                    />
                  </>
                )}
                {mic.notice}
                <ErrorToast message={chat.error || ""} />
                {issue && (
                  <div className="pg-notice" role="alert">
                    {issue}
                  </div>
                )}
              </>
            }
            controls={
              <>
                {!advanced && !opts.responses && (
                  <OutputControls {...mediaProps} />
                )}
                <IconButton
                  className="pg-settings-shortcut"
                  variant="quiet"
                  label="Generation settings"
                  icon={Settings2}
                  onClick={() => open("Settings")}
                />
                <IconButton
                  variant="quiet"
                  label="Inspect request"
                  icon={Braces}
                  onClick={() => open("Request")}
                />
                {!advanced && !sending && mic.control}
              </>
            }
          />
        </section>
        {panel && (
          <Inspector
            {...{
              opts,
              update,
              targets,
              busy,
              focus,
              lines,
              change,
              tab,
              select: setTab,
              value,
              request,
              validate,
              raw,
              setRaw: updateRaw,
            }}
            validation={chat.validation}
            checking={chat.checking}
            canValidate={canValidate}
            error={issue}
            close={() => setPanel(false)}
          />
        )}
      </div>
    </div>
  );
}
