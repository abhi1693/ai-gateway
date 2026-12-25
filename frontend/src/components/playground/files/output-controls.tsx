import { Globe } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Attachments } from "@/components/media/attachments";
import { documents, media } from "@/components/media/formats";
import type { MediaProps } from "./inputs";

export function OutputControls({
  opts,
  inputs,
  update,
  busy,
}: Readonly<MediaProps>) {
  const disabled = busy || inputs.reading;
  return (
    <>
      {opts.output !== "image" &&
        (!inputs.requiresPrompt || !!inputs.files.length) && (
          <Attachments
            disabled={disabled}
            files={inputs.files}
            setFiles={(files) => {
              void inputs.attach(files);
            }}
            error={inputs.report}
          />
        )}
      <Select
        aria-label="Output format"
        title="Output format"
        value={opts.output}
        disabled={disabled}
        onChange={(e) => {
          const output = e.currentTarget.value;
          inputs.report("");
          update({ output });
        }}
      >
        <option value="auto">Automatic</option>
        <option value="text" disabled={!inputs.supports("text")}>
          Text only
        </option>
        <option value="speech">Text to speech</option>
        {Object.entries({ Media: media, Documents: documents }).map(
          ([group, choices]) => (
            <optgroup key={group} label={group}>
              {Object.entries(choices).map(([value, label]) => (
                <option
                  key={value}
                  disabled={!inputs.supports(value)}
                  value={value}
                >
                  {label}
                </option>
              ))}
            </optgroup>
          ),
        )}
      </Select>
      {!inputs.automatic && (inputs.hasSearch || opts.search) && (
        <Button
          variant="quiet"
          className="pg-search"
          disabled={disabled}
          aria-label="Web search"
          aria-pressed={opts.search}
          title="Web search"
          onClick={() =>
            update({
              search: !opts.search,
              searchEngine: inputs.nativeSearch ? "provider" : "searxng",
            })
          }
        >
          <Icon icon={Globe} />
          <span>Search</span>
        </Button>
      )}
    </>
  );
}
