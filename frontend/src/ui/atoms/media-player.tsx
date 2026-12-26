"use client";

import { useState, type RefCallback } from "react";
import { captionSource } from "../captions";

type Captions =
  { script: string } | { url?: string; onRead: (text: string) => void };

// Native track events do not bubble. Render cue text as plain text, including
// for audio controls that cannot display a timed caption overlay.
function readCaptions(onRead: (text: string) => void) {
  return (track: HTMLTrackElement) => {
    const failed = () => onRead("");
    const loaded = () => {
      const text = Array.from(
        track.track.cues ?? [],
        (cue) => (cue as VTTCue).getCueAsHTML().textContent,
      );
      onRead(text.join(" ").trim());
    };
    track.addEventListener("load", loaded);
    track.addEventListener("error", failed);
    return () => {
      track.removeEventListener("load", loaded);
      track.removeEventListener("error", failed);
    };
  };
}

export function MediaPlayer({
  kind: Player,
  label,
  src,
  captions,
  ref,
  onPlay,
}: Readonly<{
  kind: "audio" | "video";
  label: string;
  src: string;
  captions: Captions;
  ref?: RefCallback<HTMLMediaElement>;
  onPlay?: () => void;
}>) {
  const [duration, setDuration] = useState(0);
  const local = "onRead" in captions;
  const url = local
    ? captions.url
    : duration > 0 &&
      Number.isFinite(duration) &&
      captionSource(captions.script, duration);
  return (
    <Player
      aria-label={label}
      src={src}
      ref={ref}
      onPlay={onPlay}
      controls
      playsInline
      preload="metadata"
      onLoadedMetadata={(event) => setDuration(event.currentTarget.duration)}
    >
      {url && (
        <track
          kind="captions"
          label={local ? "Local captions" : "Recording transcript"}
          default
          src={url}
          key={url}
          ref={local ? readCaptions(captions.onRead) : undefined}
        />
      )}
    </Player>
  );
}
