from dataclasses import dataclass
from typing import ClassVar

from settings import Provider

from .base import ListDefinition
from .transport import Payload


@dataclass(frozen=True)
class Together(ListDefinition):
    responses_api: ClassVar[bool] = True
    id: str = "together"
    name: str = "Together AI"
    url: str = "https://api.together.ai/v1"
    rerank_models: ClassVar[tuple[str, ...]] = ("mixedbread-ai/mxbai-rerank-large-v2",)
    translation_models: ClassVar[tuple[str, ...]] = ("openai/whisper-large-v3",)
    transcription_models: ClassVar[tuple[str, ...]] = (
        "openai/whisper-large-v3",
        "mistralai/Voxtral-Mini-3B-2507",
    )
    speech_prefixes: ClassVar[tuple[str, ...]] = (
        "hexgrad/Kokoro-",
        "canopylabs/orpheus-",
        "cartesia/sonic-",
    )

    def preset_voices(self, model: str) -> tuple[str, ...]:
        if model == "hexgrad/Kokoro-82M":
            return (
                "af_heart",
                "af_alloy",
                "af_aoede",
                "af_bella",
                "af_jessica",
                "af_kore",
                "af_nicole",
                "af_nova",
                "af_river",
                "af_sarah",
                "af_sky",
                "am_adam",
                "am_echo",
                "am_eric",
                "am_fenrir",
                "am_liam",
                "am_michael",
                "am_onyx",
                "am_puck",
                "am_santa",
                "bf_alice",
                "bf_emma",
                "bf_isabella",
                "bf_lily",
                "bm_daniel",
                "bm_fable",
                "bm_george",
                "bm_lewis",
                "jf_alpha",
                "jf_gongitsune",
                "jf_nezumi",
                "jf_tebukuro",
                "jm_kumo",
                "zf_xiaobei",
                "zf_xiaoni",
                "zf_xiaoxiao",
                "zf_xiaoyi",
                "zm_yunjian",
                "zm_yunxi",
                "zm_yunxia",
                "zm_yunyang",
                "ef_dora",
                "em_alex",
                "em_santa",
                "ff_siwis",
                "hf_alpha",
                "hf_beta",
                "hm_omega",
                "hm_psi",
                "if_sara",
                "im_nicola",
                "pf_dora",
                "pm_alex",
                "pm_santa",
            )
        return ()

    def embedding_request(
        self, provider: Provider, data: Payload
    ) -> tuple[str, Payload]:
        # Together returns floating point vectors. Encode them at delivery.
        body = dict(data)
        body.pop("encoding_format", None)
        return super().embedding_request(provider, body)

    def supports_chat(self, row: Payload) -> bool:
        if not super().supports_chat(row):
            return False
        return (row.get("type") or "chat").lower() in (
            "chat",
            "language",
            "code",
            "multimodal",
            "chat-completion",
        )
