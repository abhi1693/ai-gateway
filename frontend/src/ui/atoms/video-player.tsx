import type { ComponentProps } from "react";

export function VideoPlayer(props: ComponentProps<"video">) {
  return <video controls playsInline preload="metadata" {...props} />;
}
