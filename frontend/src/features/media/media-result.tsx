"use client";

import { useEffect, useState } from "react";
import { Input, Label, MediaPlayer } from "@/ui/atoms";

// When the response has no transcript, keep optional WebVTT files on this device.
export function MediaResult({
  kind,
  src,
  transcript,
}: Readonly<{
  kind: "audio" | "video";
  src: string;
  transcript?: string;
}>) {
  const [captions, setCaptions] = useState<string>();
  const [text, setText] = useState<string>();
  const script = transcript || text;

  useEffect(() => {
    if (captions) return () => URL.revokeObjectURL(captions);
  }, [captions]);

  return (
    <>
      <MediaPlayer
        kind={kind}
        label={"Generated " + kind}
        src={src}
        captions={
          transcript
            ? { script: transcript }
            : { url: captions, onRead: setText }
        }
      />
      {!transcript && (
        <Label>
          Add captions (.vtt)
          <Input
            type="file"
            accept=".vtt,text/vtt"
            onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              setText(undefined);
              setCaptions(
                file &&
                  URL.createObjectURL(file.slice(0, file.size, "text/vtt")),
              );
            }}
          />
        </Label>
      )}
      {text === "" && <p role="alert">Choose a valid WebVTT caption file.</p>}
      {script && (
        <details>
          <summary>Transcript</summary>
          <p>{script}</p>
        </details>
      )}
    </>
  );
}
