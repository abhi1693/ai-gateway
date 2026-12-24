"use client";

import { Checkbox } from "@/ui/molecules/fields";

export function VideoField({
  provider,
  current,
  disabled,
}: Readonly<{
  provider: string;
  current?: boolean | null;
  disabled: boolean;
}>) {
  return (
    <div className="wide provider-video">
      <Checkbox
        defaultChecked={current ?? true}
        name="video_generation"
        disabled={disabled}
      >
        {provider === "openai"
          ? "Enable OpenAI-hosted video"
          : "Enable text-to-video models"}
      </Checkbox>
      <small>
        {provider === "openai"
          ? "OpenAI bills for the model and hosted container on video requests."
          : "OpenRouter charges apply. Video models require video output and cannot use token budgets."}
      </small>
    </div>
  );
}
