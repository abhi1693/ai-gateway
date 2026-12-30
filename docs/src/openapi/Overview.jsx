import React, { useContext, useState } from "react";
import Link from "@docusaurus/Link";
import useBaseUrl from "@docusaurus/useBaseUrl";
import { Server } from "../server";
import { RequestExample, ResponseExample } from "./Operation";
import models from "@site/content/operations/listModels.json";
import groups from "@site/content/operations/groups.json";

export default function Overview() {
  const download = useBaseUrl("/inference.openapi.json");
  const { origin } = useContext(Server);
  const [status, setStatus] = useState("200");
  return (
    <div className="api-operation">
      <div className="api-doc">
        <header>
          <h1>API Reference</h1>
          <p>
            Use one workspace API token across your{" "}
            <Link to="/providers/">connected providers</Link>. Start with{" "}
            <Link to="/api-reference/models/list-models/">GET /v1/models</Link>{" "}
            and use an ID from the result in your first request.
          </p>
          <div className="api-path">
            <strong>Base URL</strong>
            <code>
              <span>{origin}</span>/v1
            </code>
          </div>
        </header>
        <div className="api-input">
          <section>
            <h2>Authentication</h2>
            <dl className="api-headers">
              <div>
                <dt>Authorization</dt>
                <dd>
                  <code>Bearer &lt;gateway-token&gt;</code>
                </dd>
              </div>
            </dl>
            <p>
              Replace <code>&lt;gateway-token&gt;</code> with a token from{" "}
              <strong>API tokens</strong>. The gateway supplies the provider
              credentials. For a complete chat example, see{" "}
              <Link to="/getting-started/api-request/">
                Send an API request
              </Link>
              .
            </p>
            <a href={download} download>
              Download OpenAPI schema
            </a>
          </section>
          <section>
            <h2>Endpoints</h2>
            <dl className="api-headers api-index">
              {Object.entries(groups).map(([label, operations]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>
                    {operations.map(({ url, title }) => (
                      <Link key={url} to={url}>
                        {title}
                      </Link>
                    ))}
                  </dd>
                </div>
              ))}
            </dl>
          </section>
        </div>
      </div>
      <div className="api-examples">
        <RequestExample data={models} origin={origin} />
        <ResponseExample
          codes={Object.keys(models.responses)}
          status={status}
          select={setStatus}
          response={models.responses[status]}
        />
      </div>
    </div>
  );
}
