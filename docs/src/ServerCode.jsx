import React, { useContext } from "react";
import CodeBlock from "@theme/CodeBlock";
import { Server } from "./server";

export default function ServerCode({ children, ...props }) {
  const { origin } = useContext(Server);
  return (
    <CodeBlock {...props}>{children.replaceAll("{server}", origin)}</CodeBlock>
  );
}
