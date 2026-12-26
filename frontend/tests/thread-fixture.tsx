import { useAui } from "@assistant-ui/react";
import { useState } from "react";
import { createRoot } from "react-dom/client";
import { Thread } from "@/features/playground/thread/thread";
import type { Line } from "@/features/playground/model";

function RuntimeActions() {
  const runtime = useAui();
  return (
    <>
      <button onClick={() => runtime.composer().send()}>Submit draft</button>
      <button onClick={() => runtime.thread().cancelRun()}>Cancel reply</button>
    </>
  );
}

const messages: Line[] = [
  {
    id: "first",
    role: "user",
    text: "Compare",
    attachments: ["same.pdf", "same.pdf"],
  },
  {
    id: "second",
    role: "developer",
    text: "Instructions",
    parts: [
      { type: "image" },
      { type: "image" },
      { type: "file", file: { filename: "file.pdf", file_data: "" } },
    ],
  },
  {
    id: "third",
    role: "assistant",
    text: "See **result** and [Help](https://docs.example.org) ![Offsite](https://images.example.org/image).",
  },
];

function Fixture() {
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [sends, setSends] = useState(0);
  return (
    <Thread
      draft={draft}
      onDraft={setDraft}
      canSend={!!draft.trim()}
      busy={busy}
      stop={busy ? () => setBusy(false) : undefined}
      submit={() => {
        setSends(sends + 1);
        setBusy(true);
      }}
      controls={<RuntimeActions />}
      before={null}
      placeholder="Message"
      rawMode={false}
      empty={null}
      actions={{}}
      working={busy ? "Generating" : ""}
      footer={<p>Submissions {sends}</p>}
      lines={messages}
    />
  );
}

createRoot(document.getElementById("root")!).render(<Fixture />);
