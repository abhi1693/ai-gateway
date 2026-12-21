import { Button } from "@/ui/atoms";
import { documents, media, suggestedOutput } from "@/components/media/formats";
import type { MediaProps } from "./inputs";

export function Suggestions({
  inputs,
  opts,
  draft,
  update,
  busy,
}: MediaProps & { draft: string }) {
  const suggested = opts.output === "auto" && suggestedOutput(draft);
  if (!suggested || busy) return null;
  return (
    <div className="pg-notice">
      <span>
        Automatic can return text.{" "}
        {inputs.supports(suggested)
          ? "Choose a format to require a file."
          : "Choose a different target for this file."}
      </span>
      {inputs.supports(suggested) && (
        <Button onClick={() => update({ output: suggested })}>
          Use {media[suggested] ?? documents[suggested]}
        </Button>
      )}
      {suggested === "video" && (
        <Button onClick={() => update({ output: "text" })}>Text only</Button>
      )}
    </div>
  );
}
