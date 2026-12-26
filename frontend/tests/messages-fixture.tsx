import { useState } from "react";
import { createRoot } from "react-dom/client";
import { Messages } from "@/features/playground/inspector/messages";
import {
  buildRequest,
  defaults,
  line,
  toLines,
} from "@/features/playground/model";

function context() {
  const files = ["QQ==", "Qg=="].map((file_data) => ({
    type: "file",
    file: { filename: "report.csv", file_data },
  }));
  return [
    ...toLines([
      {
        role: "user",
        content: [
          files[0],
          { type: "text", text: "Compare" },
          files[1],
          { type: "image_url" },
        ],
      },
    ]),
    { ...line("assistant", "Interrupted"), partial: true },
  ];
}

function Fixture() {
  const [lines, setLines] = useState(context);
  const [busy, setBusy] = useState(false);
  return (
    <>
      <button onClick={() => setBusy(!busy)}>{busy ? "Stop" : "Run"}</button>
      <Messages
        busy={busy}
        lines={lines}
        change={setLines}
        focus={lines[0]?.id}
      />
      <output aria-label="Next messages">
        {JSON.stringify(buildRequest("test", lines, defaults, false).messages)}
      </output>
    </>
  );
}
const root = document.getElementById("root");
if (root) createRoot(root).render(<Fixture />);
