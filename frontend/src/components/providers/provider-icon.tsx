import { Image } from "@/ui/atoms";
import { Server } from "lucide-react";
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
};

export function ProviderIcon({ id }: { id: string }) {
  return (
    <span className="provider-icon">
      {Object.hasOwn(icons, id) ? (
        <Image width="29" height="29" alt="" src={icons[id].src} />
      ) : (
        <Server />
      )}
    </span>
  );
}
