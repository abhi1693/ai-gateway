import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import ChoiceMenu from "./ChoiceMenu";
import { fields } from "./schema";
import styles from "./TryIt.module.css";

function TokenField({ origin }) {
  const key = "ai-gateway.docs.token:" + origin;
  const input = useRef(null);
  const [hasToken, setHasToken] = useState(false);
  const [available, setAvailable] = useState(true);

  useEffect(() => {
    try {
      input.current.value = sessionStorage.getItem(key) ?? "";
      setHasToken(!!input.current.value);
    } catch {
      setAvailable(false);
    }
  }, [key]);

  function save(value) {
    setHasToken(!!value);
    try {
      if (value) sessionStorage.setItem(key, value);
      else sessionStorage.removeItem(key);
      setAvailable(true);
    } catch {
      setAvailable(false);
    }
  }

  return (
    <div className={styles.token}>
      <div>
        <label htmlFor="try-token">API token</label>
        {hasToken && (
          <button
            type="button"
            onClick={() => {
              input.current.value = "";
              save("");
              input.current.focus();
            }}
          >
            Clear token
          </button>
        )}
      </div>
      <input
        ref={input}
        name="token"
        id="try-token"
        aria-describedby="try-token-description"
        type="password"
        placeholder="Paste your workspace token"
        required
        autoComplete="off"
        spellCheck={false}
        onChange={(event) => save(event.target.value)}
      />
      <small id="try-token-description">
        {available
          ? "Remembered in this tab for " + origin + "."
          : "Tab storage is unavailable. Changes won’t be saved."}
      </small>
    </div>
  );
}

function Field({ field: { name, schema, required, description }, prefix }) {
  const [choice, setChoice] = useState(schema.default);
  if (schema.enum) {
    return (
      <div className={styles.enum}>
        <span>{name}</span>
        <input
          type="hidden"
          name={prefix + name}
          value={choice === schema.default ? "" : choice}
        />
        <ChoiceMenu
          id={"try-" + prefix + name}
          label={name}
          options={schema.enum}
          value={choice}
          onChange={setChoice}
        />
      </div>
    );
  }
  const inputType = schema.type === "integer" ? "number" : "text";
  const file = schema.format === "binary";
  return (
    <label>
      <span>
        {name}
        {!required && <small>Optional</small>}
      </span>
      <input
        name={prefix + name}
        required={required}
        type={file ? "file" : inputType}
        min={schema.minimum}
        max={schema.maximum}
        maxLength={schema.maxLength}
        placeholder={schema.default ?? description}
        defaultValue={
          file || schema.example?.startsWith("<") ? undefined : schema.example
        }
      />
    </label>
  );
}

function requestBody(spec, values, headers) {
  if (values.has("json")) {
    const body = values.get("json").trim();
    if (!body && !spec.required) return undefined;
    try {
      JSON.parse(body);
    } catch {
      throw new Error("Enter valid JSON in the request body.");
    }
    headers.set("Content-Type", "application/json");
    return body;
  }
  if (!spec) return undefined;
  const form = new FormData();
  for (const [name, value] of values)
    if (name.startsWith("form-") && value) form.append(name.slice(5), value);
  return form;
}

function prepare(data, origin, values) {
  const token = values
    .get("token")
    .trim()
    .replace(/^Bearer\s+/i, "");
  if (!token || /\s/.test(token)) throw new Error("Enter a valid API token.");
  const headers = new Headers({ Authorization: "Bearer " + token });
  const path = data.route.replace(/\{(\w+)\}/g, (_, name) => {
    const value = values.get("path-" + name).trim();
    const parts = name === "model_id" ? value.split("/") : [value];
    if (parts.some((part) => !part || part === "." || part === ".."))
      throw new Error("Enter a valid " + name + ".");
    return parts.map(encodeURIComponent).join("/");
  });
  const url = new URL(path, origin);
  for (const p of data.parameters) {
    const value = values.get(p.in + "-" + p.name)?.trim();
    if (!value) continue;
    if (p.in === "query") url.searchParams.set(p.name, value);
    if (p.in === "header") headers.set(p.name, value);
  }
  return {
    url,
    options: {
      method: data.method,
      headers,
      body: requestBody(data.requestBody, values, headers),
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
      cache: "no-store",
    },
  };
}

function Download({ blob }) {
  const [url, setUrl] = useState();
  useEffect(() => {
    const href = URL.createObjectURL(blob);
    setUrl(href);
    return () => URL.revokeObjectURL(href);
  }, [blob]);
  const ext =
    { "audio/mpeg": "mp3", "audio/wav": "wav", "video/mp4": "mp4" }[
      blob.type
    ] ?? "bin";
  return (
    <a href={url} download={"response." + ext}>
      Download response ({blob.size.toLocaleString()} bytes)
    </a>
  );
}

async function readResult(response, update) {
  const type = response.headers.get("content-type")?.split(";")[0] || "";
  const status = response.status + " " + response.statusText;
  update({ status, type });
  if (
    type.startsWith("audio/") ||
    type.startsWith("video/") ||
    type === "application/octet-stream"
  ) {
    update({ status, type, blob: await response.blob() });
    return;
  }
  let text = "";
  if (response.body) {
    const reader = response.body
      .pipeThrough(new TextDecoderStream())
      .getReader();
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      text += value;
      if (text.length > 1000000) {
        await reader.cancel();
        update({ status, type, text: text.slice(0, 1000000), truncated: true });
        return;
      }
      if (type === "text/event-stream") update({ status, type, text });
    }
  }
  update({ status, type, text: formatResponse(type, text) });
}

function formatResponse(type, text) {
  if (!text) return "No response body.";
  if (!type.endsWith("json")) return text;
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

export default function TryIt({ data, origin, onClose }) {
  const dialog = useRef(null);
  const active = useRef(null);
  const output = useRef(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const content = data.requestBody?.content;
  const json = content?.["application/json"];
  const multipart = content?.["multipart/form-data"];
  useEffect(() => {
    const node = dialog.current;
    node.showModal();
    node.querySelector("input").focus({ preventScroll: true });
    return () => {
      active.current?.abort();
      node.close();
    };
  }, []);
  const notice =
    data.method === "POST"
      ? "Live requests can change data or incur charges."
      : "Live request";
  const hasOutput = !!(result || error);
  const complete = hasOutput && !busy;
  useEffect(() => {
    if (hasOutput) output.current.scrollIntoView({ block: "nearest" });
  }, [hasOutput, complete]);

  async function submit(event) {
    event.preventDefault();
    if (active.current) return;
    setError("");
    setResult(null);
    let request;
    try {
      request = prepare(data, origin, new FormData(event.currentTarget));
    } catch (e) {
      setError(e.message);
      return;
    }
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    try {
      const response = await fetch(request.url, {
        ...request.options,
        signal: controller.signal,
      });
      await readResult(response, setResult);
    } catch {
      setError(
        controller.signal.aborted
          ? "Stopped waiting for the response. The server may still process the request."
          : "Could not read the response. Check the server address and whether it allows requests from " +
              location.origin +
              " (CORS).",
      );
    } finally {
      active.current = null;
      setBusy(false);
    }
  }
  return createPortal(
    <dialog
      ref={dialog}
      className={styles.dialog}
      aria-labelledby="try-title"
      onClose={onClose}
    >
      <form onSubmit={submit} autoComplete="off">
        <header>
          <h2 id="try-title">{data.title}</h2>
          <button
            type="button"
            aria-label="Close"
            className={styles.close}
            onClick={() => dialog.current.close()}
          />
        </header>
        <div className={styles.scroll}>
          <div className={styles.endpoint}>
            <span className={"verb operation-" + data.method}>
              {data.method}
            </span>
            <code>
              {origin}
              {data.route}
            </code>
          </div>
          <fieldset disabled={busy}>
            <TokenField origin={origin} />
            {data.parameters.map((p) => (
              <Field key={p.in + p.name} prefix={p.in + "-"} field={p} />
            ))}
            {json && (
              <label>
                <span>
                  Request body<small>JSON</small>
                </span>
                <textarea
                  name="json"
                  required={data.requestBody.required}
                  rows={Math.min(
                    12,
                    JSON.stringify(json.example, null, 2).split("\n").length +
                      1,
                  )}
                  spellCheck={false}
                  defaultValue={JSON.stringify(json.example, null, 2)}
                />
              </label>
            )}
            {multipart &&
              fields(multipart.schema).map((f) => (
                <Field key={f.name} prefix="form-" field={f} />
              ))}
            {data.method === "DELETE" && (
              <label className={styles.confirm}>
                <input type="checkbox" required />I understand this sends a live
                delete request.
              </label>
            )}
          </fieldset>
          {hasOutput && (
            <section ref={output} className={styles.output}>
              {error && <p role="alert">{error}</p>}
              {result && (
                <>
                  <output>
                    <strong>{result.status}</strong> {result.type}
                  </output>
                  {result.text && <pre>{result.text}</pre>}
                  {result.truncated && (
                    <small>Preview limited to one million characters.</small>
                  )}
                  {result.blob && <Download blob={result.blob} />}
                </>
              )}
            </section>
          )}
        </div>
        <footer>
          <small>{busy ? "Waiting for response…" : notice}</small>
          {busy ? (
            <button
              type="button"
              className="button button--secondary"
              key="stop"
              onClick={() => active.current?.abort()}
            >
              Stop
            </button>
          ) : (
            <button type="submit" className="button button--primary">
              Send request
            </button>
          )}
        </footer>
      </form>
    </dialog>,
    document.body,
  );
}
