"use client";

import { useState, type ComponentProps } from "react";
import { captionSource } from "../captions";

export function AudioPlayer({
  transcript,
  ...props
}: Omit<ComponentProps<"audio">, "onLoadedMetadata"> & {
  transcript?: string;
}) {
  const [duration, setDuration] = useState(0);
  return (
    <audio
      controls
      preload="metadata"
      {...props}
      onLoadedMetadata={(event) => {
        setDuration(event.currentTarget.duration);
      }}
    >
      {transcript && Number.isFinite(duration) && duration > 0 && (
        <track
          kind="captions"
          label="Recording transcript"
          default
          src={captionSource(transcript, duration)}
        />
      )}
    </audio>
  );
}
