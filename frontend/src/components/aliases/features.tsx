import { Checkbox } from "@/ui/molecules/fields";
import { Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { Alias, Catalog } from "@/lib/api/generated";
import { imageKeys, imageLabels } from "@/components/image-features";
import type { EditorProps } from "./controls";
import { Effort } from "./effort";

export function Features({
  searxng,
  alias,
  change,
  catalog,
}: EditorProps & { searxng: boolean; catalog: Catalog[] }) {
  const byTarget = alias.targets.some((t) => t.reasoning_effort);
  const [first] = alias.targets;
  const account =
    first.connection &&
    catalog.find((c) => c.source.split("/")[1] === first.connection);
  const levels =
    alias.strategy === "direct" && account && first.model
      ? account.insights?.[first.model]?.reasoning_efforts
      : undefined;
  function searchHint() {
    if (!searxng || alias.search_provider === "provider")
      return " (Codex or OpenAI)";
    return alias.search_provider !== "searxng"
      ? " (Codex, OpenAI or SearXNG)"
      : "";
  }
  return (
    <div className="alias-stack">
      <section className="alias-card">
        <h2>Web search</h2>
        <Select
          aria-label="Web search"
          name="web_search"
          id="web-search"
          value={alias.web_search ?? "allow"}
          onChange={(e) =>
            change({
              web_search: e.target.value as Alias["web_search"],
              ...(e.target.value === "deny"
                ? { search_provider: null, require_search_query: false }
                : {}),
            })
          }
        >
          <option value="allow">When requested</option>
          <option value="enable">Enable on every request</option>
          <option value="deny">Disabled</option>
        </Select>
        {(alias.web_search !== "deny" || alias.require_search) && (
          <>
            {searxng && alias.web_search !== "deny" && (
              <>
                <Label>
                  Search provider
                  <Select
                    value={alias.search_provider ?? ""}
                    onChange={(e) =>
                      change({
                        search_provider: (e.target.value ||
                          null) as Alias["search_provider"],
                        require_search_query: false,
                      })
                    }
                  >
                    <option value="">Gateway default</option>
                    <option value="provider">Provider only</option>
                    <option value="searxng">SearXNG</option>
                  </Select>
                </Label>
                {alias.search_provider === "searxng" && (
                  <Label>
                    Search query
                    <Select
                      value={alias.require_search_query ? "custom" : "latest"}
                      onChange={(e) =>
                        change({
                          require_search_query: e.target.value === "custom",
                        })
                      }
                    >
                      <option value="latest">
                        Latest message unless a query is supplied
                      </option>
                      <option value="custom">Require a separate query</option>
                    </Select>
                  </Label>
                )}
              </>
            )}
            <Checkbox
              id="require-search"
              checked={!!alias.require_search}
              onChange={(e) => change({ require_search: e.target.checked })}
            >
              Require a completed web search
              {searchHint()}
            </Checkbox>
            <small>Search queries may be sent to external services.</small>
          </>
        )}
      </section>
      <section className="alias-card">
        <h2>Reasoning</h2>
        <Checkbox
          id="allow-reasoning"
          name="allow_reasoning"
          checked={alias.allow_reasoning !== false}
          onChange={(e) => change({ allow_reasoning: e.target.checked })}
        >
          Allow reasoning effort
        </Checkbox>
        {byTarget ? (
          <small>
            Reasoning effort is set on individual targets in Routing.
          </small>
        ) : (
          (alias.allow_reasoning !== false || alias.reasoning_effort) && (
            <Effort
              id="alias-effort"
              name="reasoning_effort"
              value={alias.reasoning_effort}
              levels={levels ?? undefined}
              label="Effort for all targets"
              change={(value) => change({ reasoning_effort: value })}
            />
          )
        )}
      </section>
      <section className="alias-card">
        <h2>Images</h2>
        <div>
          {imageKeys.map((key) => (
            <Checkbox
              key={key}
              name={key}
              checked={alias[key] !== false}
              onChange={(e) => change({ [key]: e.target.checked })}
            >
              {imageLabels[key]}
            </Checkbox>
          ))}
        </div>
        {(alias.image_generation === false ||
          alias.image_editing === false) && (
          <small>Edits need image output. Masks need a source image.</small>
        )}
      </section>
    </div>
  );
}
