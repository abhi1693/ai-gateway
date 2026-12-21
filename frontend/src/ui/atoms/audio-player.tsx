import type { ComponentProps } from "react";

export function AudioPlayer(props: ComponentProps<"audio">) {
  return <audio controls preload="metadata" {...props} />;
}
