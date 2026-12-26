"use client";

import { useEffect, useState } from "react";
import { Input, Label, VideoPlayer } from "@/ui/atoms";

// The generated MP4 has no separate caption payload. Keep user captions on this device.
export function VideoResult({ src }: Readonly<{ src: string }>) {
  const [captions, setCaptions] = useState<string>();
  const [invalid, setInvalid] = useState(false);

  useEffect(() => {
    if (captions) return () => URL.revokeObjectURL(captions);
  }, [captions]);

  return (
    <>
      <VideoPlayer
        src={src}
        aria-label="Generated video"
        captions={captions}
        onCaptionError={() => setInvalid(true)}
      />
      <Label>
        Add captions (.vtt)
        <Input
          type="file"
          accept=".vtt,text/vtt"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            setInvalid(false);
            setCaptions(
              file && URL.createObjectURL(file.slice(0, file.size, "text/vtt")),
            );
          }}
        />
      </Label>
      {invalid && <p role="alert">Choose a valid WebVTT caption file.</p>}
    </>
  );
}
