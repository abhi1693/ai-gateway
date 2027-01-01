from dataclasses import replace
from typing import TYPE_CHECKING, ClassVar

from .base import Model
from .capabilities import Capabilities, Metadata, modalities, reasoning_levels
from .facts import clean, number
from .media import MediaWorkflow

if TYPE_CHECKING:
    from model_registry.schema import Facts


class OpenRouterModel(Model):
    protocols: ClassVar[dict[str, str]] = {
        **Model.protocols,
        "image": "images",
        "video": "videos",
    }

    def model_facts(self, row: Metadata) -> dict[str, object]:
        info = super().model_facts(row)
        params = row.get("supported_parameters")
        if isinstance(params, list):
            info.update(
                reasoning="reasoning" in params or "reasoning_effort" in params,
                web_search="web_search_options" in params,
                structured_outputs="structured_outputs" in params,
            )
        top = row.get("top_provider")
        if isinstance(top, dict) and type(top.get("max_completion_tokens")) is int:
            info.setdefault("output", top["max_completion_tokens"])
        benchmarks = row.get("benchmarks")
        scores = (
            benchmarks.get("artificial_analysis")
            if isinstance(benchmarks, dict)
            else None
        )
        if isinstance(scores, dict):
            for key in ("intelligence_index", "decision_index", "coding_agent_index"):
                info[key] = number(scores.get(key))
        prices = row.get("pricing")
        if isinstance(prices, dict):
            # A model may publish zero token prices and bill per request.
            fee = number(prices.get("request", 0))
            if fee is None:
                return clean(info)
            if fee:
                info["request_usd"] = fee
            for k, field in zip(
                ("input_usd", "output_usd", "cache_read_usd", "cache_write_usd"),
                ("prompt", "completion", "input_cache_read", "input_cache_write"),
                strict=True,
            ):
                info[k] = number(prices.get(field), 1000000)
        return clean(info)

    def capabilities(
        self, row: Metadata, *, video_enabled: bool = False
    ) -> Capabilities:
        params = row.get("supported_parameters")
        if isinstance(params, list):
            return Capabilities(
                efforts=reasoning_levels(row),
                inputs=modalities(row, "input"),
                outputs=modalities(row, "output"),
                pcm_audio=True,
                structured="structured_outputs" in params
                or "response_format" in params,
            )
        return replace(super().capabilities(row), pcm_audio=True)

    def media_paths(self, facts: "Facts") -> list[MediaWorkflow]:
        if facts.operation == "video":
            return [
                MediaWorkflow(
                    operation="video",
                    method="video",
                    ratios=facts.ratios,
                    durations=facts.durations,
                )
            ]
        if facts.operation == "image":
            return [MediaWorkflow(operation="image", method="openrouter_images")]
        return []
