import type { ComponentProps } from "react";

export function VideoPlayer({
  captions,
  onCaptionError,
  ...props
}: ComponentProps<"video"> & {
  captions?: string;
  onCaptionError: () => void;
}) {
  return (
    <video controls playsInline preload="metadata" {...props}>
      {captions && (
        <track
          kind="captions"
          label="Local captions"
          default
          src={captions}
          key={captions}
          // Track load and error events do not bubble to the video.
          ref={(track) => {
            if (!track) return;
            const loaded = () => {
              if (!track.track.cues?.length) onCaptionError();
            };
            track.addEventListener("load", loaded);
            track.addEventListener("error", onCaptionError);
            return () => {
              track.removeEventListener("load", loaded);
              track.removeEventListener("error", onCaptionError);
            };
          }}
        />
      )}
    </video>
  );
}
