import React, {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import CodeBlock from "@theme/CodeBlock";
import useDocusaurusContext from "@docusaurus/useDocusaurusContext";
import parseServer from "./parseServer";

export const local = "http://localhost:4501";
const key = "ai-gateway.docs.server";
export const Server = createContext(null);

export function ServerProvider({ children }) {
  const {
    siteConfig: {
      customFields: { gatewayUrl: hosted },
    },
  } = useDocusaurusContext();
  const [origin, setOrigin] = useState(hosted);
  useEffect(() => {
    try {
      setOrigin(parseServer(localStorage.getItem(key)) || hosted);
    } catch {
      // Storage may be disabled in this browser.
    }
  }, [hosted]);

  const server = useMemo(() => {
    function select(value) {
      setOrigin(value);
      try {
        if (value === hosted) localStorage.removeItem(key);
        else localStorage.setItem(key, value);
      } catch {
        // Keep the selection for the current session.
      }
    }

    return { origin, select, hosted };
  }, [origin, hosted]);

  return <Server.Provider value={server}>{children}</Server.Provider>;
}

export function ServerUrl({ path }) {
  const { origin } = useContext(Server);
  return (
    <code>
      {origin}
      {path}
    </code>
  );
}

export function GatewayLink({ children }) {
  const { origin } = useContext(Server);
  return <a href={origin + "/"}>{children}</a>;
}

export function ServerCode({ children, ...props }) {
  const { origin } = useContext(Server);
  return (
    <CodeBlock {...props}>{children.replaceAll("{server}", origin)}</CodeBlock>
  );
}
