import { useState, useCallback, useEffect, useMemo } from "react";
import {
  Braces,
  CodeXml,
  FileText,
  MessageSquarePlus,
  PanelRight,
  Settings2,
  SquarePen,
  Waypoints,
  X,
} from "lucide-react";
import { Button, Icon, IconButton, Link } from "@/ui/atoms";
import type { ChatDetail } from "@/lib/api/generated";
import type { Context } from "../workspace";
import { savedPhoto } from "../media/image-inputs";
import { media, suggestedOutput } from "../media/attachments";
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
import type { Start } from "./index";
import { History, Turns } from "./history";
import { Thread } from "./thread";
import { Inspector, Metrics, type Tab } from "./inspector";
import { useTargets, TargetBar } from "./targets";
import { useInputs, FileSettings, OutputControls, Suggestions } from "./files";
import { outgoing } from "./request";
import { useConversation } from "./conversation";

function Welcome({
  prompt,
  open,
}: {
  prompt: (s: string) => void;
  open: (tab: Tab) => void;
}) {
  return (
    <div className="pg-welcome">
      <span className="pg-brand">
        <Icon icon={Waypoints} />
      </span>
      <h2>What would you like to try?</h2>
      <div className="pg-starters">
        <Button
          variant="quiet"
          onClick={() =>
            prompt("Summarize the following in three bullet points:\n\n")
          }
        >
          <Icon icon={FileText} />
          Summarize text
        </Button>
        <Button
          variant="quiet"
          onClick={() =>
            prompt("Explain this code and suggest improvements:\n\n")
          }
        >
          <Icon icon={CodeXml} />
          Review code
        </Button>
        <Button variant="quiet" onClick={() => open("Messages")}>
          <Icon icon={MessageSquarePlus} />
          Add context
        </Button>
      </div>
    </div>
  );
}

export function Studio({ ctx, initial }: { ctx: Context; initial: Start }) {
  const [lines, setLines] = useState<Line[]>(() =>
    initial.chat ? resultLines(initial.chat) : (initial.messages ?? []),
  );
  const [draft, setDraft] = useState(initial.draft ?? "");
  const [opts, configure] = useState(initial.options);
  const [raw, setJSON] = useState<string | null>(null);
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
  const [tab, select] = useState<Tab>("Settings");
  const [focus, setFocus] = useState<string>();
  const [modified, mark] = useState(false);
  const [settingsChanged, setSettingsChanged] = useState(false);
  const [showSettings, expand] = useState(!initial.chat);
  const targets = useTargets(ctx, opts.output, initial);
  const inputs = useInputs(targets, opts, initial.source, initial.inputs);
  function open(section: Tab) {
    select(section);
    setPanel(true);
  }
  const onSaved = useCallback(
    (saved: ChatDetail) => {
      if (raw !== null) configure(savedOptions(saved.request));
      setSettingsChanged(false);
      setLines(resultLines(saved));
      setDraft("");
      setJSON(null);
      mark(false);
      expand(false);
      inputs.reset();
    },
    [inputs.reset, raw],
  );
  const chat = useConversation(ctx, initial.chat ?? null, onSaved);
  const { value, busy, clearValidation } = chat;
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
  const sent = record(value?.request.image);
  const context = independent ? [] : lines;
  const latest = lines.at(-1);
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
    changed();
    setSettingsChanged(true);
    configure((old) => ({ ...old, ...patch }));
    if (patch.output) expand(true);
  }
  function compose(text: string) {
    changed();
    setDraft(text);
  }
  function change(next: Line[]) {
    changed();
    setLines(next);
    mark(true);
  }
  function setRaw(next: string | null) {
    changed();
    setJSON(next);
  }
  function edit(m: Line) {
    if (m.role === "user" && !m.parts?.length && !draft && !native) {
      change(lines.slice(0, lines.indexOf(m)));
      compose(m.text);
      document.querySelector<HTMLTextAreaElement>(".pg-input")?.focus();
    } else if (native && value) {
      setRaw(JSON.stringify(value.request, null, 2));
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
      setRaw(null);
      update({ output: "image", image: {}, search: false });
      expand(true);
    } catch (e) {
      chat.report((e as Error).message);
    } finally {
      inputs.setReading(false);
    }
  }
  const { request, issue } = outgoing(
    targets,
    context,
    draft,
    opts,
    inputs,
    raw,
  );
  const ready =
    !!request && targets.ready && !busy && !issue && (advanced || inputs.ready);
  const hasMessage =
    advanced ||
    !!draft.trim() ||
    (modified &&
      latest?.role === "user" &&
      !!latest.text.trim() &&
      !inputs.parts.length);
  const canSend =
    ready &&
    hasMessage &&
    !(
      opts.output === "auto" &&
      !advanced &&
      suggestedOutput(draft) === "video"
    );
  function submit() {
    if (canSend && request) chat.run(token, request);
  }
  function validate() {
    if (ready && request) chat.run(token, request, true);
  }
  const budgetBlocked = ["cost_unbounded", "cost_budget_exhausted"].includes(
    String(record(value?.response?.error).code),
  );
  const ableToRetry =
    (!budgetBlocked || settingsChanged) &&
    !!value &&
    !isDirty &&
    !busy &&
    targets.ready &&
    !inputs.reading &&
    lastFormat === opts.output &&
    !!request &&
    !issue &&
    !inputs.error;
  function retry() {
    if (!ableToRetry || !request || !value) return;
    chat.run(token, regenerate(value.request, request, settingsChanged));
  }
  const failed =
    value && value.status !== "completed" && value.status !== "running";
  const displayed = chat.live ?? lines;
  const mediaProps = { inputs, opts, targets, update, busy };
  const headerTitle = value?.chat.title;
  const empty =
    !displayed.length && !mediaForm && !initial.from && !sending && !advanced;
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
            working={
              sending && !chat.streaming
                ? "Generating…"
                : value?.status === "running"
                  ? "Waiting for this turn to finish…"
                  : ""
            }
            actions={{
              edit: advanced ? undefined : edit,
              retry: ableToRetry && !failed ? retry : undefined,
              editImage: !isDirty && !inputs.reading ? editImage : undefined,
            }}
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
                  <>
                    {!!sent.mask && (
                      <small className="pg-mask">
                        Edit mask · mask.png
                        {!!sent.preserve_unmasked && (
                          <span>Unmasked pixels preserved</span>
                        )}
                      </small>
                    )}
                    {failed && (
                      <div className="pg-notice">
                        <span role="alert">
                          {value.status === "cancelled"
                            ? "Generation stopped."
                            : messageProblem(value.response) ||
                              "This turn was " +
                                value.status +
                                ". Check the trace before retrying."}
                        </span>
                        {ableToRetry && <Button onClick={retry}>Retry</Button>}
                      </div>
                    )}
                    <div className="pg-foot">
                      <Turns value={value} />
                      <Metrics value={value} />
                    </div>
                    {value.number < value.chat.turns && (
                      <small>
                        This is an earlier turn. Sending adds a new turn and
                        keeps later versions.
                      </small>
                    )}
                    {modified && (
                      <div className="pg-notice">
                        Editing context for your next request.
                        <Link href={chatURL(value.chat.id, value.number)}>
                          Discard edits
                        </Link>
                      </div>
                    )}
                  </>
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
                    <Button variant="quiet" onClick={() => setRaw(null)}>
                      Back to composer
                    </Button>
                  </div>
                )}
                {!advanced && !sending && (
                  <>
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
                        onClick={() => expand(true)}
                      >
                        <Icon icon={Settings2} />
                        Output settings
                      </Button>
                    )}
                    <Suggestions {...mediaProps} draft={draft} />
                    {inputs.error &&
                      (!mediaForm || opts.output !== "image") && (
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
                        {opts.output !== "image" &&
                          (inputs.photos.source ||
                            inputs.photos.references.length > 0) && (
                            <Button onClick={() => inputs.reset()}>
                              Remove images
                            </Button>
                          )}
                      </div>
                    )}
                  </>
                )}
                {(issue || chat.error) && (
                  <div className="pg-notice" role="alert">
                    {issue || chat.error}
                  </div>
                )}
              </>
            }
            controls={
              <>
                {!advanced && <OutputControls {...mediaProps} />}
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
              </>
            }
          />
          <div className="pg-save-note">
            Saved in workspace · Charges may apply
          </div>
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
              select,
              value,
              request,
              validate,
              raw,
              setRaw,
            }}
            validation={chat.validation}
            checking={chat.checking}
            canValidate={ready && hasMessage}
            error={issue}
            close={() => setPanel(false)}
          />
        )}
      </div>
    </div>
  );
}
