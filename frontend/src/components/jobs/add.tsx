"use client";
import { replacePage } from "@/lib/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Plus, RefreshCw } from "lucide-react";
import {
  getGetWorkspaceJobQueryKey,
  getGetWorkspaceJobResultQueryKey,
  useGetWorkspaceJobResult,
  getGetJobCapabilitiesQueryKey,
  useGetJobCapabilities,
  useGetWorkspaceJob,
  useGetWorkspace,
  type WorkspaceJob,
  getListJobTargetsQueryKey,
  useListJobTargets,
  useSubmitWorkspaceJob,
  type SubmitJobRequest,
} from "@/lib/api/generated";
import { Button, Icon, Input, Label, Link, Select, Textarea } from "@/ui/atoms";
import { Field, Combobox } from "@/ui/molecules/fields";
import { Workspace, type Context } from "../workspace";
import { Missing } from "../resources";
import { JobError, problem, jobTokens, newKey, pending } from "./shared";
import { ImageOptions } from "./image-options";
import { artifacts } from "./result";
import { jobDefaults, type JobDefaults } from "./links";
import {
  JobImages,
  imageConflict,
  imageRequest,
  orderedImages,
  savedPhoto,
  type Photo,
  type ImageInputs,
} from "./image-inputs";

import {
  Attachments,
  type VideoSettings,
  type ImageSettings,
  lastPrompt,
  suggestedOutput,
  documents,
  media,
  compatible,
  supportNote,
  promptBody,
  mode,
} from "./attachments";

function requestBody(text: string): SubmitJobRequest {
  if (!text.trim()) throw new Error("Enter a request.");
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    throw new Error("Enter valid JSON.");
  }
  if (!body || !Array.isArray(body.messages) || !body.messages.length)
    throw new Error("Include a nonempty messages array.");
  if (
    ["provider", "pool", "model", "stream_options"].some((k) => k in body) ||
    body.stream
  )
    throw new Error("Choose the target above and omit streaming options.");
  return body;
}

function VideoAccess({ ctx }: { ctx: Context }) {
  const connections = Object.entries(ctx.data.providers).filter(
    ([, p]) => p.video_generation != null,
  );
  const enabled = connections.some(([, p]) => p.video_generation);
  const [current, details] =
    connections.find(([, p]) => !p.video_generation) ?? [];
  const canAdd = ctx.data.provider_catalog.some(
    (p) =>
      p.id === "openrouter" ||
      (p.id === "openai" && p.methods.includes("api_key")),
  );
  return (
    <div className="job-suggestion">
      <span>
        No video generator is available to this token.{" "}
        {current
          ? details?.provider_id === "openai"
            ? "Enable OpenAI-hosted video on this provider account and refresh. Model and container charges apply."
            : "Enable text-to-video on an OpenRouter account, then refresh. Provider charges apply."
          : enabled
            ? "Check enabled models, token access and usage limits. Refresh after making changes."
            : canAdd
              ? "Add an OpenAI API key or OpenRouter account and enable video. Provider charges apply."
              : "Check your provider accounts, enabled models and token access."}
      </span>
      <Link
        variant="secondary"
        href={
          current
            ? "/providers/connections/provider-" + current + "/edit"
            : enabled
              ? "/tokens"
              : canAdd
                ? "/providers/connections/add"
                : "/providers/connections"
        }
        target="_blank"
        rel="noopener noreferrer"
      >
        {current
          ? "Edit " + current
          : enabled
            ? "Check tokens"
            : canAdd
              ? "Add provider account"
              : "Check provider accounts"}
      </Link>
    </div>
  );
}

function JobForm({
  ctx,
  source,
  reuse,
  defaults,
}: {
  ctx: Context;
  source?: WorkspaceJob;
  reuse?: { prompt: string; search: boolean; output?: string; image?: Photo };
  defaults?: JobDefaults;
}) {
  const { revision, tokens, owner } = ctx.data;
  const workspace = useGetWorkspace();
  const { available, status } = jobTokens(tokens);
  const [token, setToken] = useState(
    source
      ? (available.find((t) => t.id === source.token_id)?.id ?? "")
      : available.length === 1
        ? available[0].id
        : "",
  );
  const initialOutput =
    reuse?.output ||
    (reuse && suggestedOutput(reuse.prompt)) ||
    (defaults?.image ? "image" : "auto");
  const initialTarget =
    initialOutput === "video" ? "" : (source?.target ?? defaults?.target ?? "");
  const [scope, setScope] = useState(defaults?.scope);
  const [target, setTargetValue] = useState(initialTarget);
  const [clip, setClip] = useState<VideoSettings>({});
  const [picture, setPicture] = useState<ImageSettings>(
    defaults?.settings ?? {},
  );
  const [photos, setPhotos] = useState<ImageInputs>({
    source: reuse?.image,
    references: [],
  });
  const [photoError, setPhotoError] = useState("");
  const [expected, setExpected] = useState(defaults?.inputs);
  const [loadingPhotos, setLoadingPhotos] = useState(false);
  const ordered = orderedImages(photos);
  const selectedFiles = ordered.map((item) => item.file);
  const pictureRequest = imageRequest(photos, picture);
  function setTarget(value: string) {
    setClip({});
    setTargetValue(value);
  }
  const [manual, setManual] = useState(!!initialTarget);
  const [files, setFiles] = useState<File[]>([]);
  const [output, setOutput] = useState(initialOutput);
  const [search, setSearch] = useState(
    initialOutput !== "video" && !!reuse?.search,
  );
  const [voice, setVoice] = useState("alloy");
  const [reading, setReading] = useState(false);
  const [lookUp, setLookUp] = useState("");
  useEffect(() => {
    if (!manual) return;
    const id = window.setTimeout(() => setLookUp(target.trim()), 450);
    return () => window.clearTimeout(id);
  }, [manual, target]);
  const [prompt, setPrompt] = useState(reuse?.prompt ?? "");
  const [json, setJson] = useState(false);
  const [advanced, setAdvanced] = useState<string | null>(null);
  const [error, setError] = useState("");
  const key = useRef("");
  const params = { revision, token_id: token };
  const selected = available.some((t) => t.id === token);
  const video = !json && output === "video";
  const image = !json && output === "image";
  const awaitingInputs =
    image &&
    expected &&
    (expected.source !== !!photos.source ||
      expected.mask !== !!photos.mask ||
      expected.references !== photos.references.length);
  const listing = {
    ...params,
    ...(scope && { source: scope }),
    ...(video && { video: true }),
    ...(image && { image: true }),
  };
  const catalog = useListJobTargets(listing, {
    query: {
      queryKey: [...getListJobTargetsQueryKey(listing), owner],
      enabled: selected && !manual,
      // Keep the selected ID visible while the catalog changes. Only a fresh
      // listing may authorize submission.
      placeholderData: selected && !manual && target ? [target] : undefined,
    },
  });
  const probing = selected && !!target.trim() && !json;
  const ready = manual
    ? lookUp === target.trim()
    : !!catalog.data?.includes(target);
  const query = { ...params, target: target.trim() };
  const capabilities = useGetJobCapabilities(query, {
    query: {
      queryKey: [...getGetJobCapabilitiesQueryKey(query), owner],
      enabled: probing && ready,
      retry: false,
      refetchOnWindowFocus: false,
      staleTime: 30000,
    },
  });
  const variants = probing && ready ? capabilities.data?.variants : undefined;
  const pendingCheck =
    probing &&
    ((!ready && (manual || catalog.isFetching)) ||
      (ready && capabilities.isLoading));
  const emptyCatalog =
    (video || image) &&
    selected &&
    !manual &&
    !catalog.isFetching &&
    !catalog.isError &&
    catalog.data?.length === 0;
  const noVideo = video && emptyCatalog;
  const supportsVideo = compatible(variants, [], "video", false);
  const supportsImage = compatible(variants, [], "image", false);
  const supportsSearch = compatible(
    variants,
    image ? selectedFiles : [],
    image ? "image" : "auto",
    true,
    undefined,
    image ? pictureRequest : undefined,
    ordered,
  );
  const imageOnly =
    !!variants?.length &&
    variants.every(
      (v) =>
        v.output_modalities?.length === 1 && v.output_modalities[0] === "image",
    );
  const imageModes = image
    ? (variants?.filter((v) => v.output_modalities?.includes("image")) ?? [])
    : [];
  const nativeImages = imageModes.filter((v) => v.image_backend);
  const onlyNative =
    imageModes.length > 0 && nativeImages.length === imageModes.length;
  const videoOnly =
    !!variants?.length &&
    variants.every(
      (v) =>
        v.output_modalities?.length === 1 && v.output_modalities[0] === "video",
    );
  const videoModes =
    variants?.filter((v) => v.output_modalities?.includes("video")) ?? [];
  const hosted =
    video && videoModes.some((v) => v.video_backend === "openai_hosted");
  const promptOnly =
    imageOnly ||
    onlyNative ||
    videoOnly ||
    (video &&
      videoModes.length > 0 &&
      videoModes.every((v) => !!v.video_backend));
  const generators = video
    ? (variants?.filter((v) => compatible([v], files, "video", search)) ?? [])
    : [];
  const ratios = [...new Set(generators.flatMap((v) => v.video_aspect_ratios))];
  const durations = [
    ...new Set(
      generators
        .filter(
          (v) =>
            !clip.aspect_ratio ||
            v.video_aspect_ratios.includes(clip.aspect_ratio),
        )
        .flatMap((v) => v.video_durations),
    ),
  ].sort((a, b) => a - b);
  const conflict =
    probing &&
    !pendingCheck &&
    !compatible(
      variants,
      image ? selectedFiles : files,
      output,
      search,
      video ? clip : undefined,
      image ? pictureRequest : undefined,
      ordered,
    );
  const suggested =
    !json && output === "auto" && !videoOnly && !imageOnly
      ? suggestedOutput(prompt)
      : "";
  const note = suggested ? null : supportNote(variants, files, output);
  function supportsFormat(value: string) {
    return (
      !probing ||
      (!pendingCheck &&
        !capabilities.isError &&
        compatible(variants, [], value, false))
    );
  }
  function chooseOutput(value: string) {
    changed();
    setExpected(undefined);
    setClip({});
    setPicture({});
    setPhotoError("");
    setOutput(value);
  }
  const submit = useSubmitWorkspaceJob({
    request: ctx.options,
    mutation: { gcTime: 0 },
  });
  const busy = loadingPhotos || reading || submit.isPending || submit.isSuccess;
  const text = json ? (advanced ?? "") : prompt;
  const canSubmit =
    selected &&
    suggested !== "video" &&
    !pendingCheck &&
    !awaitingInputs &&
    !conflict &&
    (!image || (!photoError && files.length === 0)) &&
    (!(video || image) ||
      ((image ? supportsImage : supportsVideo) &&
        !capabilities.isError &&
        (manual || !catalog.isError))) &&
    (json || mode(output) !== "audio" || !!voice.trim()) &&
    !!text.trim() &&
    !!target.trim() &&
    (manual || (!catalog.isPlaceholderData && catalog.data?.includes(target)));

  function changed() {
    // Keep the same key for a retry when the network outcome is unknown.
    key.current = "";
    setError("");
  }
  async function queue(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy || !canSubmit) return;
    let request;
    try {
      setReading(true);
      request = json
        ? requestBody(text)
        : await promptBody(
            text,
            image ? ordered : files,
            output,
            search,
            voice,
            clip,
            pictureRequest,
          );
    } catch (e) {
      setError((e as Error).message);
      return;
    } finally {
      setReading(false);
    }
    setError("");
    key.current ||= newKey();
    try {
      const job = await submit.mutateAsync({
        data: {
          revision,
          token_id: token,
          target: target.trim(),
          request,
          idempotency_key: key.current,
        },
      });
      replacePage("/jobs/" + job.id);
    } catch (e) {
      setError(problem(e));
    }
  }

  if (!available.length)
    return (
      <div className="panel">
        <h2>
          {tokens.length ? "No active API tokens" : "Create an API token first"}
        </h2>
        <p>Jobs use a workspace token’s access and usage limits.</p>
        <Link href={tokens.length ? "/tokens" : "/tokens/add"}>
          {tokens.length ? "Manage API tokens" : "Create API token"}
        </Link>
      </div>
    );

  return (
    <section className="panel job-form">
      {source && (
        <p className="job-note">
          <Link href={"/jobs/" + source.id}>Job {source.id.slice(0, 8)}</Link>{" "}
          {reuse?.image
            ? "· Using the result as the source. Enter an edit instruction and review the target."
            : reuse
              ? initialOutput === "video"
                ? "· Prompt copied. Choose a video model. Web search and attachments were left out."
                : "· Latest prompt and web search setting copied. Review the target and output, then add any files you need."
              : "has no saved input. Re-enter the prompt or request JSON to run it again."}
        </p>
      )}
      <form onSubmit={queue} aria-busy={busy} autoComplete="off">
        <Field
          label="API token"
          hint="This token’s permissions and usage limits apply to the job."
        >
          {(props) => (
            <Select
              {...props}
              value={token}
              disabled={busy}
              required
              onChange={(e) => {
                changed();
                setToken(e.target.value);
                const next =
                  defaults?.target ?? (reuse?.image ? initialTarget : "");
                setTarget(next);
                setManual(!!next);
              }}
            >
              <option value="" disabled>
                Choose a token
              </option>
              {tokens.map((t, i) => (
                <option
                  key={t.id}
                  value={t.id}
                  disabled={!available.includes(t)}
                >
                  {t.name} · {t.id.slice(0, 8)}
                  {status[i] === "Active" ? "" : " · " + status[i]}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Target">
          {(props) => (
            <>
              {!selected ? (
                <Input
                  {...props}
                  disabled
                  placeholder="Select an API token first"
                />
              ) : manual ? (
                <Input
                  {...props}
                  required
                  maxLength={320}
                  placeholder="provider/name/model, pool/name/model or route/name"
                  value={target}
                  disabled={busy}
                  onChange={(e) => {
                    changed();
                    setTarget(e.target.value);
                  }}
                />
              ) : catalog.data?.length ? (
                <Combobox
                  key={token}
                  inputId={props.id}
                  disabled={busy}
                  label="Target"
                  value={target}
                  choices={[
                    {
                      value: "",
                      label: target
                        ? "Clear target"
                        : video
                          ? "Choose a video model or route"
                          : image
                            ? "Choose an image model or route"
                            : "Choose a model or route",
                    },
                    ...catalog.data.map((id) => ({ value: id, label: id })),
                  ]}
                  onChange={(id) => {
                    changed();
                    setTarget(id);
                  }}
                />
              ) : (
                <Input
                  {...props}
                  disabled
                  placeholder={
                    catalog.isFetching
                      ? "Looking up models and routes…"
                      : video
                        ? "No video models available"
                        : image
                          ? "No image models available"
                          : "No targets available"
                  }
                />
              )}
              {selected && !manual && catalog.error && (
                <JobError error={catalog.error} />
              )}
              {scope && (
                <div className="job-actions">
                  <small>Models from {scope}</small>
                  <Button
                    type="button"
                    variant="quiet"
                    disabled={busy}
                    onClick={() => {
                      changed();
                      setTarget("");
                      setScope(undefined);
                    }}
                  >
                    Show all targets
                  </Button>
                </div>
              )}
              {selected && (
                <div className="job-actions">
                  {!manual && (
                    <Button
                      type="button"
                      variant="quiet"
                      disabled={
                        busy || catalog.isFetching || workspace.isFetching
                      }
                      onClick={async () => {
                        // A connection can be enabled in a second tab. Keep the draft
                        // and let a new workspace revision reload the authorized targets.
                        const refreshed = await workspace.refetch();
                        if (
                          refreshed.isError ||
                          refreshed.data?.owner !== owner ||
                          refreshed.data.revision !== revision
                        )
                          return;
                        void catalog.refetch();
                        if (probing && ready) void capabilities.refetch();
                      }}
                    >
                      <Icon icon={RefreshCw} />
                      Refresh
                    </Button>
                  )}
                  <Button
                    type="button"
                    variant="quiet"
                    disabled={busy}
                    onClick={() => {
                      changed();
                      setManual(!manual);
                      setScope(undefined);
                      setTarget("");
                    }}
                  >
                    {manual ? "Choose from catalog" : "Enter target manually"}
                  </Button>
                </div>
              )}
            </>
          )}
        </Field>
        <Field className={json ? "wide" : undefined} label="Input format">
          {(props) => (
            <Select
              {...props}
              value={json ? "json" : "prompt"}
              disabled={busy || ordered.length > 0}
              onChange={(e) => {
                changed();
                if (e.target.value === "json" && advanced === null)
                  setAdvanced(
                    JSON.stringify(
                      { messages: [{ role: "user", content: prompt }] },
                      null,
                      2,
                    ),
                  );
                setJson(e.target.value === "json");
              }}
            >
              <option value="prompt">Prompt</option>
              <option value="json">Chat Completions JSON</option>
            </Select>
          )}
        </Field>
        {!json && (
          <Field label="Output format">
            {(props) => (
              <Select
                {...props}
                disabled={busy || ordered.length > 0}
                value={output}
                onChange={(e) => chooseOutput(e.target.value)}
              >
                <option value="auto">Automatic</option>
                <option value="text" disabled={videoOnly || imageOnly}>
                  Text only
                </option>
                <optgroup
                  label="Export answer as"
                  disabled={videoOnly || imageOnly}
                >
                  {Object.entries(documents).map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </optgroup>
                <optgroup label="Generate with model">
                  {Object.entries(media).map(([key, label]) => (
                    <option
                      key={key}
                      value={key}
                      disabled={!supportsFormat(key)}
                    >
                      {label}
                    </option>
                  ))}
                </optgroup>
              </Select>
            )}
          </Field>
        )}
        {ordered.length > 0 && (
          <small className="wide">
            Remove the image inputs to change the input or output format.
          </small>
        )}
        {image &&
          (nativeImages.length > 0 ||
            picture.size ||
            picture.aspect_ratio ||
            picture.quality) && (
            <ImageOptions
              variants={nativeImages}
              value={
                photos.preserve
                  ? { quality: picture.quality, size: pictureRequest.size }
                  : picture
              }
              fixedSize={!!photos.preserve}
              disabled={busy}
              onChange={(value) => {
                changed();
                setPicture(value);
              }}
            />
          )}
        {ratios.length > 0 && (
          <Field label="Aspect ratio">
            {(props) => (
              <Select
                {...props}
                value={clip.aspect_ratio ?? ""}
                disabled={busy}
                onChange={(e) => {
                  changed();
                  const ratio = e.target.value;
                  const duration = clip.duration;
                  setClip({
                    ...(ratio ? { aspect_ratio: ratio } : {}),
                    ...(duration &&
                    generators.some(
                      (v) =>
                        (!ratio || v.video_aspect_ratios.includes(ratio)) &&
                        v.video_durations.includes(duration),
                    )
                      ? { duration }
                      : {}),
                  });
                }}
              >
                <option value="">Model default</option>
                {ratios.map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        )}
        {durations.length > 0 && (
          <Field label="Clip length">
            {(props) => (
              <Select
                {...props}
                value={String(clip.duration ?? "")}
                disabled={busy}
                onChange={(e) => {
                  changed();
                  const duration = Number(e.target.value);
                  setClip({
                    ...(clip.aspect_ratio
                      ? { aspect_ratio: clip.aspect_ratio }
                      : {}),
                    ...(duration ? { duration } : {}),
                  });
                }}
              >
                <option value="">Model default</option>
                {durations.map((n) => (
                  <option key={n} value={n}>
                    {n} {n === 1 ? "second" : "seconds"}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        )}
        {!json && mode(output) === "audio" && (
          <Field
            label="Voice"
            hint="Use a voice supported by this model."
            className="wide"
          >
            {(props) => (
              <Input
                {...props}
                maxLength={80}
                pattern="[a-zA-Z0-9_.\-]+"
                required
                disabled={busy}
                value={voice}
                onChange={(e) => {
                  changed();
                  setVoice(e.target.value);
                }}
              />
            )}
          </Field>
        )}
        {!json && (
          <div className="job-hints wide" aria-live="polite">
            {image && emptyCatalog ? (
              <small>
                No image generator is available to this token. Check model
                access and enabled provider accounts, then refresh.
              </small>
            ) : noVideo ? (
              <VideoAccess ctx={ctx} />
            ) : pendingCheck ? (
              <small>Checking supported formats…</small>
            ) : probing && capabilities.isError ? (
              <small>
                {video
                  ? "Couldn’t confirm video support. Refresh or choose another target."
                  : image
                    ? "Couldn’t confirm image support. Refresh or choose another target."
                    : "Couldn’t confirm this target’s formats. The provider may reject the request."}
              </small>
            ) : image && !target ? (
              <small>
                {selected
                  ? "Only targets with image output are listed."
                  : "Choose an API token to see its image models."}
              </small>
            ) : nativeImages.length > 0 ? (
              <small>
                {onlyNative &&
                nativeImages.every(
                  (v) => v.image_backend !== "openrouter_images",
                )
                  ? "OpenAI returns one PNG. Use an instruction alone or add images below."
                  : "Only models supporting all selected image options can be used."}{" "}
                Larger images and higher quality may cost more.
              </small>
            ) : imageOnly ? null : hosted ? (
              <small>
                {videoModes.every((v) => v.video_backend === "openai_hosted")
                  ? "OpenAI renders this animation in a hosted container."
                  : "This target may use an OpenAI-hosted container."}{" "}
                Keep the scene short. The container has no web access.{" "}
                {capabilities.data?.max_output_tokens && (
                  <>
                    Reasoning and code share a limit of{" "}
                    {capabilities.data.max_output_tokens.toLocaleString(
                      "en-US",
                    )}{" "}
                    output tokens.{" "}
                  </>
                )}
                Model and container charges apply. MP4 up to 12 MiB.
              </small>
            ) : videoOnly ? (
              <small>
                Use one text prompt. Longer clips may cost more. The OpenRouter
                download limit is 12 MiB.
              </small>
            ) : video && !target ? (
              <small>
                {selected
                  ? "Only targets that advertise video generation are listed."
                  : "Choose an API token to see its video models."}
              </small>
            ) : (
              note && <small>{note}</small>
            )}
            {output in documents && (
              <small>
                AI Gateway will create this file from the answer.{" "}
                {["xlsx", "tsv", "csv"].includes(output)
                  ? "Ask for a table or JSON rows."
                  : output === "json"
                    ? "Ask for valid JSON."
                    : ""}
              </small>
            )}
          </div>
        )}
        <Field
          className="wide"
          label={json ? "Request JSON" : "Prompt"}
          hint={
            json
              ? "Include messages and optional parameters. Set the target above. Jobs do not stream."
              : undefined
          }
        >
          {(props) => (
            <Textarea
              {...props}
              className={json ? "job-json" : undefined}
              required
              rows={json ? 10 : 5}
              disabled={busy}
              spellCheck={false}
              placeholder={
                json
                  ? undefined
                  : image
                    ? "Describe the image or edit. For example, replace the badge with the logo in reference 1 and keep everything else unchanged."
                    : "What should the model do?"
              }
              value={text}
              onChange={(e) => {
                changed();
                (json ? setAdvanced : setPrompt)(e.target.value);
              }}
            />
          )}
        </Field>
        {!json && (
          <>
            {suggested && (
              <div className="job-suggestion wide" aria-live="polite">
                <span>
                  {pendingCheck
                    ? "Checking supported formats…"
                    : !supportsFormat(suggested)
                      ? suggested === "video"
                        ? "This target can’t create a video. Choose a video model or request a text response."
                        : "Choose a target that supports " +
                          (media[suggested] ?? documents[suggested]) +
                          " to request this file. Automatic can return text."
                      : suggested === "video"
                        ? "Choose a video file or a text response before queuing."
                        : "Automatic can return text. Select an output format to require a file."}
                </span>
                {supportsFormat(suggested) && (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => chooseOutput(suggested)}
                  >
                    {suggested === "video"
                      ? supportsVideo
                        ? "Require video"
                        : "Choose video model"
                      : "Use " + (media[suggested] ?? documents[suggested])}
                  </Button>
                )}
                {suggested === "video" && (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => chooseOutput("text")}
                  >
                    Text only
                  </Button>
                )}
              </div>
            )}
            {((!image && !promptOnly && !emptyCatalog) || files.length > 0) && (
              <Attachments
                files={files}
                disabled={busy}
                setFiles={(next) => {
                  changed();
                  setFiles(next);
                  setPhotoError("");
                }}
                error={setError}
              />
            )}
            {image && files.length > 0 && (
              <small className="wide">
                Assign your attachments to image inputs or remove them before
                queuing.
              </small>
            )}
            {awaitingInputs && expected && (
              <div className="job-actions wide">
                <small role="status">
                  Match the route simulation before queuing.{" "}
                  {[
                    expected.source && "Source image",
                    expected.references > 0 &&
                      expected.references +
                        (expected.references === 1
                          ? " reference"
                          : " references"),
                    expected.mask && "PNG mask",
                    expected.preserve && "Pixel protection",
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </small>
                <Button
                  type="button"
                  variant="quiet"
                  disabled={busy}
                  onClick={() => setExpected(undefined)}
                >
                  Use different inputs
                </Button>
              </div>
            )}
            {image && (
              <JobImages
                value={photos}
                capabilities={capabilities.data}
                variants={imageModes}
                disabled={busy}
                onReading={setLoadingPhotos}
                problem={photoError}
                setProblem={setPhotoError}
                attachments={files}
                clearAttachments={() => setFiles([])}
                onChange={(next) => {
                  changed();
                  if (
                    expected &&
                    photos.mask &&
                    next.mask &&
                    next.preserve !== photos.preserve
                  )
                    setExpected({ ...expected, preserve: !!next.preserve });
                  setPhotos(
                    expected?.preserve && next.mask && !photos.mask
                      ? { ...next, preserve: true }
                      : next,
                  );
                }}
              />
            )}
            {((!promptOnly && !emptyCatalog) || search) && (
              <Label className="check wide">
                <Input
                  type="checkbox"
                  disabled={busy || (!search && !supportsSearch)}
                  checked={search}
                  onChange={(e) => {
                    changed();
                    setSearch(e.target.checked);
                  }}
                />
                Web search
                {!supportsSearch && " · Unavailable for this target"}
              </Label>
            )}
            {conflict && !emptyCatalog && (
              <div className="wide" role="alert">
                {imageOnly && !image
                  ? "Select Image under Output format to generate a picture."
                  : image && !supportsImage
                    ? "Choose a target with confirmed image output."
                    : image
                      ? imageConflict(imageModes, photos)
                      : videoOnly && output !== "video"
                        ? "Select Video (.mp4) under Output format to generate a clip."
                        : video && !supportsVideo
                          ? "This target has no confirmed video output. Choose a video model or route."
                          : "This target can’t handle the selected attachments and output options together. Choose another model or route, or change your selection."}
              </div>
            )}
          </>
        )}
        {json && (files.length > 0 || output !== "auto" || search) && (
          <small className="wide">
            Only the JSON below the target is submitted. Switch to Prompt to use
            your selected files and options.
          </small>
        )}
        <small className="wide">
          Provider charges may apply. The workspace encrypts the request and
          result. Results include the conversation by default. The request stays
          available for restart for 24 hours after the job finishes.
        </small>
        {error && (
          <div role="alert" className="wide">
            {error}
          </div>
        )}
        <div className="actions wide">
          <Link
            variant="secondary"
            href={source ? "/jobs/" + source.id : "/jobs"}
          >
            Cancel
          </Link>
          <Button type="submit" variant="primary" disabled={busy || !canSubmit}>
            <Icon icon={Plus} />
            {loadingPhotos
              ? "Checking images…"
              : busy
                ? "Queuing…"
                : "Queue job"}
          </Button>
        </div>
      </form>
    </section>
  );
}

function EditResult({
  ctx,
  job,
  filename,
  url,
}: {
  ctx: Context;
  job: WorkspaceJob;
  filename: string;
  url: string;
}) {
  const [image, setImage] = useState<Photo>();
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    savedPhoto(filename, url)
      .then((photo) => {
        if (active) setImage(photo);
      })
      .catch((err) => {
        if (active)
          setError(
            err instanceof Error ? err.message : "Couldn’t open this image.",
          );
      });
    return () => {
      active = false;
    };
  }, [filename, url]);
  if (error)
    return (
      <p role="alert">
        {error} <Link href={"/jobs/" + job.id}>View original job</Link>
      </p>
    );
  if (!image) return <p role="status">Opening source image…</p>;
  return (
    <JobForm
      ctx={ctx}
      source={job}
      reuse={{ prompt: "", search: false, output: "image", image }}
    />
  );
}

function ReuseJob({
  ctx,
  id,
  image,
}: {
  ctx: Context;
  id: string;
  image: string | null;
}) {
  const query = useGetWorkspaceJob(id, {
    query: {
      queryKey: [...getGetWorkspaceJobQueryKey(id), ctx.data.owner],
      retry: false,
    },
  });
  const result = useGetWorkspaceJobResult(id, {
    query: {
      queryKey: [...getGetWorkspaceJobResultQueryKey(id), ctx.data.owner],
      gcTime: 0,
      retry: false,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      enabled: query.data?.status === "succeeded",
    },
  });
  if (query.isError || result.isError)
    return <JobError error={query.error ?? result.error} />;
  if (!query.data || result.isLoading)
    return <p role="status">Loading prompt…</p>;
  if (image !== null) {
    const choices = result.data?.choices;
    const item =
      Array.isArray(choices) && /^[1-6]$/.test(image)
        ? artifacts(id, choices[0]?.message)[Number(image) - 1]
        : null;
    if (item?.kind !== "image")
      return (
        <p role="alert">
          This image is unavailable.{" "}
          <Link href={"/jobs/" + id}>View original job</Link>
        </p>
      );
    return (
      <EditResult
        ctx={ctx}
        job={query.data}
        filename={item.filename}
        url={item.url}
      />
    );
  }
  const prompt = lastPrompt(result.data?.input_messages);
  if (!prompt)
    return (
      <p>
        The prompt is unavailable. <Link href="/jobs/add">Start a new job</Link>
      </p>
    );
  const format = result.data?.requested_output;
  const output =
    typeof format === "string"
      ? format === "mp4" || format === "video"
        ? "video"
        : format === "text" ||
            Object.hasOwn(documents, format) ||
            Object.hasOwn(media, format)
          ? format
          : undefined
      : undefined;
  return (
    <JobForm
      ctx={ctx}
      source={query.data}
      reuse={{
        prompt,
        search: result.data?.web_search_requested === true,
        output,
      }}
    />
  );
}

function ReenterJob({ ctx, id }: { ctx: Context; id: string }) {
  const query = useGetWorkspaceJob(id, {
    query: { queryKey: [...getGetWorkspaceJobQueryKey(id), ctx.data.owner] },
  });
  if (query.isError) return <JobError error={query.error} />;
  if (!query.data) return <p role="status">Loading job…</p>;
  if (pending(query.data.status) || query.data.input_available)
    return <Link href={"/jobs/" + id}>View original job</Link>;
  return <JobForm ctx={ctx} source={query.data} />;
}

export function NewJob() {
  return (
    <Workspace title="Jobs" page="New job">
      {(ctx) => {
        const params = new URLSearchParams(window.location.search);
        const from = params.get("from");
        if (from !== null)
          return /^[a-f0-9]{32}$/.test(from) ? (
            <ReuseJob
              key={ctx.data.owner + from + params.get("image")}
              ctx={ctx}
              id={from}
              image={params.get("image")}
            />
          ) : (
            <Missing href="/jobs" />
          );
        const id = params.get("restart");
        if (id === null) {
          return (
            <JobForm
              key={ctx.data.owner}
              ctx={ctx}
              defaults={jobDefaults(params)}
            />
          );
        }
        return /^[a-f0-9]{32}$/.test(id) ? (
          <ReenterJob key={ctx.data.owner + id} ctx={ctx} id={id} />
        ) : (
          <Missing href="/jobs" />
        );
      }}
    </Workspace>
  );
}
