import inter from "@fontsource-variable/inter/files/inter-latin-wght-normal.woff2";
import React from "react";
import Head from "@docusaurus/Head";
import { useLocation } from "@docusaurus/router";
import useBaseUrl from "@docusaurus/useBaseUrl";
import { ServerProvider } from "../server";

export default function Root({ children }) {
  const { pathname } = useLocation();
  const catalog = useBaseUrl("ai-catalog.json");
  const schema = useBaseUrl("inference.openapi.json");
  return (
    <ServerProvider>
      {process.env.NODE_ENV === "production" && (
        <Head>
          <link
            rel="preload"
            as="font"
            type="font/woff2"
            href={inter}
            crossOrigin="anonymous"
          />
          <link rel="ai-catalog" href={catalog} />
          <link
            rel="service-desc"
            type="application/vnd.oai.openapi+json"
            href={schema}
          />
          {pathname.endsWith("/") && (
            <link
              rel="alternate"
              type="text/markdown"
              href={pathname + "index.md"}
            />
          )}
        </Head>
      )}
      {children}
    </ServerProvider>
  );
}
