export type Approval = { attempt: string; url: string };

const providers = {
  openrouter: {
    brand: "OpenRouter",
    authorization:
      "Approve a new API key on OpenRouter. Choose a credit limit and expiration there. Your OpenRouter balance pays for requests.",
    setup:
      "Disconnecting removes the saved key here. Revoke unused keys on OpenRouter.",
  },
  gemini: {
    brand: "Google",
    authorization:
      "Use your Google Cloud project for Gemini API quota and billing.",
    setup:
      "Enable the Generative Language API in this project. Google requests Cloud access.",
  },
  xai: {
    brand: "Grok",
    authorization:
      "Connect an eligible Grok subscription. The approval screen may say Grok Build.",
    setup: "Approve the device code only on xAI’s site.",
  },
  openai: {
    brand: "ChatGPT",
    authorization:
      "Use your ChatGPT subscription through Codex. No API key is needed.",
    setup:
      "Enable device code authorization in ChatGPT security settings if prompted.",
  },
};

export function signInDetails(provider: string) {
  const key = Object.hasOwn(providers, provider)
    ? (provider as keyof typeof providers)
    : "openai";
  return {
    ...providers[key],
    prefix: key === "openai" ? "codex-" : "provider-",
  };
}

export function reconnectHint(renaming: boolean, google: boolean) {
  if (renaming) return "Save the new name before reauthorizing.";
  return google
    ? "Use Continue with Google to change your Cloud project."
    : "Use this to renew your authorization and apply these settings.";
}

export function pollFailure(status?: number) {
  if (status === 401) return "sign-in";
  if (status === 400 || status === 404 || status === 409) return "restart";
  return "pause";
}
