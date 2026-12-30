import React, { useContext, useRef, useState } from "react";
import parseServer from "./parseServer";
import { local, Server } from "./server";
import styles from "./ServerPicker.module.css";

export default function ServerPicker({ mobile }) {
  const { origin, select, hosted } = useContext(Server);
  const panel = useRef(null);
  const [error, setError] = useState(false);
  if (mobile) return null; // The top bar already includes the picker on small screens.

  const options =
    hosted === local
      ? [[local, "Local"]]
      : [
          [hosted, "Hosted"],
          [local, "Local"],
        ];
  const label =
    options.find(([url]) => url === origin)?.[1] ?? new URL(origin).host;

  function choose(value) {
    select(value);
    panel.current.hidePopover();
  }

  function apply(event) {
    event.preventDefault();
    const url = parseServer(event.currentTarget.elements.server.value.trim());
    if (url) choose(url);
    else setError(true);
  }

  return (
    <div className={styles.picker}>
      <button
        className={styles.trigger}
        popoverTarget="gateway-server"
        aria-label={`Server: ${label}`}
        title={origin}
      >
        <span>{label}</span>
      </button>
      <div
        ref={panel}
        popover="auto"
        id="gateway-server"
        className={styles.panel}
        onToggle={(event) => {
          if (event.newState === "closed") {
            setError(false);
            panel.current.querySelector("form").reset();
          }
        }}
      >
        <strong>Gateway server</strong>
        {options.map(([url, name]) => (
          <button
            key={url}
            className={styles.option}
            aria-pressed={origin === url}
            onClick={() => choose(url)}
          >
            {name}
            <small>{url}</small>
          </button>
        ))}
        <form onSubmit={apply}>
          <label htmlFor="server-url">Custom server URL</label>
          <input
            id="server-url"
            name="server"
            inputMode="url"
            autoComplete="off"
            placeholder="https://gateway.example.com"
            defaultValue={origin === hosted || origin === local ? "" : origin}
            aria-invalid={error}
            aria-describedby={error ? "server-error" : undefined}
            onChange={() => setError(false)}
          />
          {error && (
            <div role="alert" id="server-error">
              Enter an HTTP or HTTPS server address without credentials, paths
              or query parameters.
            </div>
          )}
          <button type="submit" className="button button--primary">Apply</button>
        </form>
      </div>
    </div>
  );
}
