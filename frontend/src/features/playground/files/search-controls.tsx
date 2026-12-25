import { Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { MediaProps } from "./inputs";

export function SearchControls({
  opts,
  inputs,
  update,
  busy,
}: Readonly<MediaProps>) {
  if (!inputs.hasSearxng || !(opts.search || inputs.automatic)) return null;
  return (
    <div className="pg-search-controls">
      {inputs.nativeSearch && !inputs.automatic ? (
        <Label>
          Search provider
          <Select
            disabled={busy}
            value={inputs.useSearxng ? "searxng" : "provider"}
            onChange={(e) =>
              update({
                searchEngine: e.target.value as "provider" | "searxng",
              })
            }
          >
            <option value="provider">Provider web search</option>
            <option value="searxng">SearXNG</option>
          </Select>
        </Label>
      ) : (
        <strong>SearXNG</strong>
      )}
    </div>
  );
}
