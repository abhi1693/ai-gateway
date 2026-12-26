import type {
  ChatDetail,
  SpeechVariant,
  WorkspaceJob,
  ChatHistory,
  GetWorkspaceJobResult200,
  SendChat,
  SendPlaygroundTranscription200,
  TargetCapabilities,
  TargetVariant,
  PlaygroundTarget,
} from "@/lib/api/generated";

export const chatId = "a".repeat(32);
export const turnId = "b".repeat(32);
export const targetName = "personal/astra";
export const target: PlaygroundTarget = {
  id: targetName,
  is_alias: false,
  owned_by: "personal",
};
const now = Math.floor(Date.now() / 1000);
export function submission(fields: Partial<SendChat> = {}): SendChat {
  return {
    turn_id: turnId,
    token_id: "notebook",
    revision: 7,
    request: {
      model: targetName,
      messages: [{ role: "user", content: "Show a summary" }],
    },
    ...fields,
  };
}

export function chat(fields: Partial<ChatDetail> = {}): ChatDetail {
  return {
    chat: {
      id: chatId,
      title: "Notebook chat",
      head: turnId,
      turns: 1,
      updated: now,
    },
    created: now,
    duration_ms: 150,
    first_token_ms: 100,
    http_status: 200,
    number: 1,
    request_id: null,
    trace_id: null,
    status: "completed",
    request: submission().request,
    response: {
      model: targetName,
      choices: [
        {
          index: 0,
          message: { role: "assistant", content: "Summary complete" },
        },
      ],
    },
    token_id: "notebook",
    ...fields,
  };
}

export function capabilities(...variants: TargetVariant[]): TargetCapabilities {
  return {
    is_alias: false,
    max_output_tokens: 2048,
    variants: variants.length ? variants : [variant()],
  };
}

export function variant(fields: Partial<TargetVariant> = {}): TargetVariant {
  return {
    audio_formats: [],
    image_backend: null,
    image_editing: false,
    image_references: false,
    image_mask: false,
    image_qualities: [],
    image_sizes: [],
    input_modalities: ["text"],
    output_modalities: ["text"],
    parameters: ["stream", "temperature", "max_completion_tokens", "top_p"],
    reasoning_efforts: null,
    video_aspect_ratios: [],
    video_backend: null,
    video_durations: [],
    web_search: false,
    ...fields,
  };
}

export const jobId = "d".repeat(32);

export function job(fields: Partial<WorkspaceJob> = {}): WorkspaceJob {
  return {
    id: jobId,
    created_at: now - 60,
    as_of: now,
    finished_at: now - 55,
    expires_at: now + 3600,
    started_at: now - 58,
    start_by: now + 300,
    status: "succeeded",
    target: targetName,
    token_id: "notebook",
    token_name: "Notebook",
    input_available: true,
    trace_id: null,
    provider_hint: null,
    provider_status: 200,
    error_code: null,
    restart_of: null,
    http_status: 200,
    ...fields,
  };
}
export function history(...turns: ChatDetail[]): ChatHistory {
  return { items: turns.map((item) => item.chat), more: false };
}
export function result(
  fields: GetWorkspaceJobResult200 = {},
): GetWorkspaceJobResult200 {
  return {
    input_messages: [
      { role: "system", content: "Not copied" },
      { role: "user", content: "Explain streams" },
    ],
    choices: [{ message: { content: "A sequence of events" } }],
    requested_output: "text",
    ...fields,
  };
}

export const listener: PlaygroundTarget = {
  ...target,
  id: "personal/listener",
};
export const fallbackListener: PlaygroundTarget = {
  id: "alternative/listener",
  owned_by: "alternative",
  is_alias: false,
};
export const voiceRoute: PlaygroundTarget = {
  id: "dictate",
  owned_by: "workspace",
  is_alias: true,
};
export function transcription(text: string): SendPlaygroundTranscription200 {
  return { text };
}

export const imageTarget = variant({
  image_backend: "openai_images",
  image_editing: true,
  image_references: true,
  image_mask: true,
  input_modalities: ["text", "image"],
  output_modalities: ["image"],
  image_sizes: ["1024x1024"],
  image_qualities: ["high"],
});

export function imageResult(...urls: string[]) {
  return result({
    requested_output: "image",
    choices: [
      {
        message: {
          role: "assistant",
          content: "Rendered",
          images: urls.map((url) => ({
            type: "image_url",
            image_url: { url },
          })),
        },
      },
    ],
  });
}

export const videoTarget = variant({
  output_modalities: ["video"],
  video_aspect_ratios: ["16:9", "1:1"],
  video_durations: [4, 8],
  video_backend: "openrouter",
  parameters: ["video"],
});
export const hostedVideo = variant({
  output_modalities: ["video"],
  video_backend: "openai_hosted",
  parameters: ["video"],
  video_aspect_ratios: ["9:16"],
  video_durations: [4],
});
export const audioTarget = variant({
  output_modalities: ["audio"],
  audio_formats: ["wav", "mp3"],
  parameters: ["audio"],
});

export const speechFormats: SpeechVariant[] = [
  {
    audio_formats: ["wav"],
    voices: ["alpha", "beta"],
    speed_range: [0.5, 1.5],
    supported_parameters: ["speed", "instructions"],
  },
  {
    audio_formats: ["wav"],
    voices: ["beta", "gamma"],
    speed_range: [1, 2],
    supported_parameters: ["speed"],
  },
  { audio_formats: ["mp3"], voices: [], supported_parameters: [] },
];
