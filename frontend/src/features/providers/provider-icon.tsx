import { Image } from "@/ui/atoms";
import { Box, Server } from "lucide-react";
import anthropic from "@lobehub/icons-static-svg/icons/anthropic.svg";
import cerebras from "@lobehub/icons-static-svg/icons/cerebras-color.svg";
import bfl from "@lobehub/icons-static-svg/icons/bfl.svg";
import google from "@lobehub/icons-static-svg/icons/google-color.svg";
import meta from "@lobehub/icons-static-svg/icons/meta-color.svg";
import minimax from "@lobehub/icons-static-svg/icons/minimax-color.svg";
import moonshot from "@lobehub/icons-static-svg/icons/moonshot.svg";
import zai from "@lobehub/icons-static-svg/icons/zai.svg";
import deepseek from "@lobehub/icons-static-svg/icons/deepseek-color.svg";
import groq from "@lobehub/icons-static-svg/icons/groq-text.svg";
import mistral from "@lobehub/icons-static-svg/icons/mistral-color.svg";
import openrouter from "@lobehub/icons-static-svg/icons/openrouter-color.svg";
import fireworks from "@lobehub/icons-static-svg/icons/fireworks-color.svg";
import typesafe from "@lobehub/icons-static-svg/icons/typesafeai.svg";
import together from "@lobehub/icons-static-svg/icons/together-color.svg";
import ollama from "@lobehub/icons-static-svg/icons/ollama.svg";
import vllm from "@lobehub/icons-static-svg/icons/vllm-color.svg";
import lmstudio from "@lobehub/icons-static-svg/icons/lmstudio.svg";
import openai from "@lobehub/icons-static-svg/icons/openai.svg";
import gemini from "@lobehub/icons-static-svg/icons/gemini-color.svg";
import xai from "@lobehub/icons-static-svg/icons/xai.svg";

const icons: Record<string, { src: string }> = {
  openai,
  anthropic,
  cerebras,
  gemini,
  xai,
  deepseek,
  groq,
  mistral,
  openrouter,
  fireworks,
  together,
  typesafe,
  ollama,
  vllm,
  lmstudio,
  "black-forest-labs": bfl,
  google,
  meta,
  minimax,
  moonshot,
  zai,
};

function BrandIcon({
  id,
  fallback: Fallback,
}: Readonly<{
  id: string;
  fallback: typeof Box;
}>) {
  return (
    <span className="provider-icon">
      {Object.hasOwn(icons, id) ? (
        <Image width="29" height="29" alt="" src={icons[id].src} />
      ) : (
        <Fallback />
      )}
    </span>
  );
}

export function ProviderIcon({ id }: Readonly<{ id: string }>) {
  return <BrandIcon id={id} fallback={Server} />;
}

export function ModelIcon({ creator }: Readonly<{ creator?: string }>) {
  return <BrandIcon id={creator ?? ""} fallback={Box} />;
}
