"use client";

import type { Offer } from "./format";
import { durations } from "./profile";

const methodNames = {
  openai_images: "OpenAI Images",
  openai_responses_image: "Image tool via Responses",
  codex: "Image generation via Codex",
  openrouter_images: "OpenRouter Images",
  openai_hosted: "Hosted video rendering",
  video: "OpenRouter Video",
};

export function MediaPaths({ offer }: Readonly<{ offer: Offer }>) {
  if (!offer.media.length) return null;
  return (
    <div className="catalog-workflows">
      <h4>Media through AI Gateway</h4>
      {offer.media.map((path) => (
        <div key={path.method}>
          <strong>{methodNames[path.method]}</strong>
          {path.method === "openai_hosted" && (
            <p>
              Requires hosted video access. OpenAI bills for the model and
              rendering container.
            </p>
          )}
          {path.method === "video" && (
            <p>Requires video enabled on this account.</p>
          )}
          {path.method === "openrouter_images" && (
            <p>
              Reference limits depend on the account listing and upload limits.
              Masks are unavailable.
            </p>
          )}
          {path.image && (
            <>
              <p>
                {path.image.image_editing
                  ? "Editing available"
                  : "Generation only"}
                {path.image.image_references ? " · References" : ""}
                {path.image.image_mask ? " · Optional mask" : ""}
              </p>
              {!!path.image.image_output_formats?.length && (
                <p>
                  Formats ·{" "}
                  {path.image.image_output_formats.join(", ").toUpperCase()}
                </p>
              )}
              {path.image.image_sizes.length > 0 && (
                <p>Sizes · {path.image.image_sizes.join(", ")}</p>
              )}
              {path.image.image_qualities.length > 0 && (
                <p>Quality · {path.image.image_qualities.join(", ")}</p>
              )}
            </>
          )}
          {path.durations?.length ? <p>{durations(path.durations)}</p> : null}
          {path.ratios?.length ? <p>{path.ratios.join(" · ")}</p> : null}
        </div>
      ))}
    </div>
  );
}
