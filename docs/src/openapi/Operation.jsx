import React, { useContext, useEffect, useState } from "react";
import CodeBlock from "@theme/CodeBlock";

import { Server } from "../server";
import { constraints, fields, typeName } from "./schema";
import { clients, example } from "./examples";
import TryIt from "./TryIt";
import ChoiceMenu from "./ChoiceMenu";
import "./reference.css";

function Values({ schema }) {
  const variants = schema.anyOf ?? [schema];
  const values = variants.flatMap((item) => item.enum ?? []);
  const patterns = variants.flatMap((item) =>
    item.pattern ? [item.pattern] : [],
  );
  if (!values.length && !patterns.length) return null;
  const choices = (
    <div className="api-values">
      {values.map((value) => (
        <code key={value}>{value}</code>
      ))}
    </div>
  );
  return (
    <>
      {values.length > 5 ? (
        <details>
          <summary>Allowed values ({values.length})</summary>
          {choices}
        </details>
      ) : (
        choices
      )}
      {patterns.map((pattern) => (
        <details key={pattern}>
          <summary>Validation pattern</summary>
          <code>{pattern}</code>
        </details>
      ))}
    </>
  );
}

function Fields({ items }) {
  return (
    <dl className="api-fields">
      {items.map(({ name, schema: s, required, description }) => {
        const nested = fields(s);
        const limits = constraints(s);
        return (
          <div key={name}>
            <dt>
              <code>{name}</code> <span>{typeName(s)}</span>{" "}
              {required && <strong>Required</strong>}
            </dt>
            <dd>
              {description || s.description}
              {limits && <div className="api-limits">{limits}</div>}
              <Values schema={s} />
              {!!nested.length && (
                <details>
                  <summary>
                    <span>Show child attributes</span>
                    <span>Hide child attributes</span>
                  </summary>
                  <Fields items={nested} />
                </details>
              )}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

function Shape({ content, showFormat = true }) {
  return Object.entries(content ?? {}).map(([mime, media]) => {
    const schema = media.schema ?? {};
    const items = fields(schema);
    return (
      <div key={mime}>
        {showFormat && <code>{mime}</code>}
        {items.length ? (
          <Fields items={items} />
        ) : (
          media.schema && <p>{typeName(media.schema)}</p>
        )}
      </div>
    );
  });
}

function ResponseDetails({ codes, status, select, response }) {
  const formats = Object.keys(response.content ?? {});
  return (
    <section aria-label="Response" className="response-details">
      <header>
        <h2>Response</h2>
        <ChoiceMenu
          id="api-response-status"
          label="Response status"
          value={status}
          options={codes}
          onChange={select}
        />
        {formats.length === 1 && <code>{formats[0]}</code>}
      </header>
      {response.description !== "Successful response" && (
        <p>{response.description}</p>
      )}
      {response.headers && (
        <>
          <h3>Response headers</h3>
          <Fields
            items={Object.entries(response.headers).map(([name, h]) => ({
              name,
              ...h,
            }))}
          />
        </>
      )}
      <Shape
        key={status}
        content={response.content}
        showFormat={formats.length > 1}
      />
    </section>
  );
}

export function ResponseExample({ codes, status, select, response }) {
  const json = response.content?.["application/json"];
  const tabs = (
    <fieldset className="api-status" aria-label="Response status">
      {codes.map((code) => (
        <button
          key={code}
          aria-pressed={status === code}
          onClick={() => select(code)}
        >
          {code}
        </button>
      ))}
    </fieldset>
  );
  return (
    <section aria-label="Response example" className="response-example">
      {json?.example ? (
        <CodeBlock language="json" title={tabs}>
          {JSON.stringify(json.example, null, 2)}
        </CodeBlock>
      ) : (
        <div className="response-other">
          {tabs}
          <p>
            {response.content
              ? Object.keys(response.content).join(" or ")
              : response.description}
          </p>
        </div>
      )}
    </section>
  );
}

const languageKey = "ai-gateway.docs.requestLanguage";

export function RequestExample({ data, origin }) {
  const [trying, setTrying] = useState(false);
  const [language, setLanguage] = useState("cURL");
  useEffect(() => {
    try {
      const saved = localStorage.getItem(languageKey);
      if (Object.hasOwn(clients, saved)) setLanguage(saved);
    } catch {
      // Storage is optional.
    }
  }, []);
  function choose(value) {
    setLanguage(value);
    try {
      localStorage.setItem(languageKey, value);
    } catch {
      // Keep the current selection even when storage is disabled.
    }
  }
  const { syntax, code, note } = example(language, data, origin);
  return (
    <div className="api-request">
      <CodeBlock
        language={syntax}
        title={
          <>
            <span className="request-label">Request</span>
            <button
              type="button"
              aria-haspopup="dialog"
              className="api-try"
              onClick={() => setTrying(true)}
            >
              Try it
            </button>
            <ChoiceMenu
              id="api-language"
              label="Request language"
              value={language}
              options={Object.keys(clients)}
              onChange={choose}
            />
          </>
        }
      >
        {code}
      </CodeBlock>
      {trying && (
        <TryIt
          key={origin}
          data={data}
          origin={origin}
          onClose={() => setTrying(false)}
        />
      )}
      {note && <small>{note}</small>}
    </div>
  );
}

export default function Operation({ data }) {
  return <OperationPage key={data.operationId} data={data} />;
}

function OperationPage({ data }) {
  const { origin } = useContext(Server);
  const {
    title,
    method,
    route,
    description,
    parameters = [],
    requestBody,
    responses,
  } = data;
  const codes = Object.keys(responses);
  const [status, setStatus] = useState(codes[0]);
  const selection = {
    codes,
    status,
    select: setStatus,
    response: responses[status],
  };

  return (
    <div className="api-operation">
      <div className="api-doc">
        <header>
          <h1>{title}</h1>
          {description && <p>{description}</p>}
          <div className="api-path">
            <span className={"verb operation-" + method}>{method}</span>{" "}
            <code>
              <span>{origin}</span>
              {route
                .split("/")
                .slice(1)
                .map((part, index, segments) => (
                  <React.Fragment key={segments.slice(0, index + 1).join("/")}>
                    <wbr />/{part}
                  </React.Fragment>
                ))}
            </code>
          </div>
        </header>
        <div className="api-input">
          <section>
            <h2>Request headers</h2>
            <dl className="api-headers">
              <div>
                <dt>Authorization</dt>
                <dd>
                  <code>Bearer &lt;gateway-token&gt;</code>
                </dd>
              </div>
              {parameters
                .filter((p) => p.in === "header")
                .map((p) => (
                  <div key={p.name}>
                    <dt>{p.name}</dt>
                    <dd>Optional. {p.description}</dd>
                  </div>
                ))}
            </dl>
          </section>
          {["path", "query"].map((location) => {
            const items = parameters.filter((p) => p.in === location);
            return (
              items.length > 0 && (
                <section key={location}>
                  <h2>
                    {location[0].toUpperCase() + location.slice(1)} parameters
                  </h2>
                  <Fields items={items} />
                </section>
              )
            );
          })}
          {requestBody && (
            <section>
              <header>
                <h2>Request body</h2>
                <span>{requestBody.required ? "Required" : "Optional"}</span>
                <code>{Object.keys(requestBody.content)[0]}</code>
              </header>
              <Shape content={requestBody.content} showFormat={false} />
            </section>
          )}
          <ResponseDetails {...selection} />
        </div>
      </div>
      <div className="api-examples">
        <RequestExample data={data} origin={origin} />
        <ResponseExample {...selection} />
      </div>
    </div>
  );
}
