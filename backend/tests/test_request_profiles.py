"""The discovery API may expose only request shapes the route can handle."""

import pytest
from config.settings import Alias, FeaturePolicy
from identity.token_policy import Policy
from models import facts
from models.capabilities import Capabilities, modalities, reasoning_levels
from models.claude import Claude
from models.decision import DecisionModel
from models.discovery import discover_profile
from models.gpt import GPT
from models.openrouter import OpenRouterModel
from models.search import SearchGPT

CHAT = {"messages": [{"role": "user", "content": "hello"}]}
VIDEO = Capabilities(
    protocol="video",
    outputs=("video",),
    video_ratios=("16:9",),
    video_durations=(5,),
    media_min_tokens=512,
    usage=False,
)
IMAGE = Capabilities(
    protocol="openai_images", inputs=("text", "image"), outputs=("image",), usage=False
)
SEARCH = {"web_search_options": {"provider": "searxng"}}


def test_advertised_levels_modalities_and_provider_specific_facts():
    row = {
        "capabilities": {
            "reasoning": {"supported_efforts": ["high", "off", "high", "INVALID"]},
            "inputModalities": [{"type": "image"}, "text"],
        },
        "architecture": {"input_modalities": ["unknown"]},
    }
    assert reasoning_levels(row) == ("high", "off")
    assert modalities(row, "input") == ("text", "image")
    assert modalities(row, "output") is None
    assert facts.modalities("not an object") == {}
    info = Claude("claude").model_facts(
        {
            "capabilities": {
                "thinking": {
                    "types": {
                        "adaptive": {"supported": True},
                        "disabled": {"supported": True},
                    }
                },
                "effort": {"supported": True, "high": {"supported": True}},
            }
        }
    )
    assert info["reasoning"] is True
    assert info["reasoning_efforts"] == ["none", "high"]
    data = OpenRouterModel("one").model_facts(
        {
            "supported_parameters": ["reasoning_effort", "structured_outputs"],
            "top_provider": {"max_completion_tokens": 456},
        }
    )
    assert data["output"] == 456
    assert data["structured_outputs"] is True
    assert data["web_search"] is False
    assert data["reasoning"] is True
    assert DecisionModel("judge").model_facts({})["streaming"] is False


@pytest.mark.parametrize("service", [GPT("gpt"), SearchGPT("gpt-5-search-api")])
def test_dedicated_media_preserves_protocol_and_chat_never_claims_direct_images(
    service,
):
    assert service.request_capabilities(IMAGE) == IMAGE
    caps = service.capabilities({"output_modalities": ["image"]})
    assert caps.outputs == ("text",)


def test_chat_with_moderation_uses_its_own_input_policy():
    caps = Capabilities(moderation=("text",))
    request = {**CHAT, "_moderation": {}}
    assert caps.unsupported(request, None) is None
    assert caps.unsupported(request, 1) == "usage_reporting_unavailable"
    request["messages"] = [{"role": "user", "content": [{"type": "image_url"}]}]
    assert caps.unsupported(request, None) == "moderation_text_required"


@pytest.mark.parametrize(
    "protocol", ["rerank", "moderation", "transcription", "speech"]
)
def test_request_and_dedicated_model_must_agree(protocol):
    caps = Capabilities(protocol=protocol, speech_formats=("wav",))
    assert caps.unsupported(CHAT, None) == protocol + "_request_required"
    request = {**CHAT, "_" + protocol: {}, "audio": {"format": "wav"}}
    code = (
        "unsupported_speech_format"
        if protocol == "speech"
        else "unsupported_" + protocol
    )
    assert Capabilities().unsupported(request, None) == code
    assert caps.unsupported(request, 10) == "usage_reporting_unavailable"


@pytest.mark.parametrize(
    "caps,fields,budget,expected",
    [
        (IMAGE, {"modalities": ["image"]}, 10, "usage_reporting_unavailable"),
        (
            Capabilities(outputs=("text",)),
            {"modalities": ["audio"]},
            None,
            "unsupported_audio_output",
        ),
        (
            Capabilities(pcm_audio=True),
            {"modalities": ["audio"], "audio": {"format": "mp3"}},
            None,
            "unsupported_audio_format",
        ),
        (
            Capabilities(structured=False),
            {"response_format": {"type": "json_object"}},
            None,
            "structured_output_not_supported",
        ),
        (Capabilities(usage=False), {}, 10, "usage_reporting_unavailable"),
        (VIDEO, {"video": {"duration": 4}}, None, "unsupported_video_options"),
        (VIDEO, {}, None, "video_request_required"),
        (
            VIDEO,
            {"modalities": ["video"], "max_tokens": 511},
            None,
            "invalid_token_limit",
        ),
        (
            VIDEO,
            {"modalities": ["video"], "max_completion_tokens": True},
            None,
            "invalid_token_limit",
        ),
        (
            VIDEO,
            {"modalities": ["video"], "temperature": 0},
            None,
            "unsupported_video_request",
        ),
        (VIDEO, {"modalities": ["video"]}, 1, "video_budget_unsupported"),
    ],
)
def test_route_rejects_unavailable_options_before_dispatch(
    caps, fields, budget, expected
):
    assert caps.unsupported(CHAT | fields, budget) == expected


def test_native_video_minimum_applies_to_both_policy_and_inline_limit():
    body = CHAT | {
        "modalities": ["video"],
        "video": {"duration": 5, "aspect_ratio": "16:9"},
        "max_tokens": 512,
    }
    assert VIDEO.unsupported(body, None, max_tokens=511) == "invalid_token_limit"
    assert VIDEO.unsupported(body, None, max_tokens=512) is None


def test_search_provider_and_modalities_must_be_available(monkeypatch):
    body = CHAT | SEARCH
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    assert (
        Capabilities(search_only=True).unsupported(body, None)
        == "web_search_not_supported"
    )
    assert Capabilities().unsupported(body, None) == "searxng_unconfigured"
    monkeypatch.setenv("SEARXNG_URL", "http://search.test")
    assert Capabilities().unsupported(body, None) is None
    assert (
        Capabilities().unsupported(body | {"modalities": ["audio"]}, None)
        == "unsupported_search_output"
    )


def profile(caps, *, features=None, alias=None, **options):
    return discover_profile(
        caps,
        FeaturePolicy.model_validate({"defaults": features or {}}),
        "demo",
        {},
        alias=(
            Alias(
                targets=[{"connection": "demo", "catalog": True}],
                strategy="balanced",
                **alias,
            )
            if alias is not None
            else None
        ),
        **({"policy": None, "codex": False} | options),
    )


def test_discovery_retains_restricted_supported_subset():
    responses = profile(Capabilities(protocol="responses"))
    assert "stop" not in responses.parameters
    assert "temperature" in responses.parameters
    assert (
        profile(Capabilities(structured=True), alias={"structured_output": "require"})
        is not None
    )
    shape = profile(
        Capabilities(outputs=("text", "image"), structured=True),
        alias={"structured_output": "require"},
    )
    assert shape.output_modalities == ("text",)
    limited = profile(
        IMAGE, features={"image_editing": False, "image_references": False}
    )
    assert limited.input_modalities == ("text",)
    assert profile(VIDEO, media="video", limit=512) is not None


@pytest.mark.parametrize(
    "caps,options",
    [
        (
            Capabilities(search_only=True, web_search=True),
            {"search_provider": "searxng"},
        ),
        (
            Capabilities(web_search=True),
            {
                "search_provider": "provider",
                "alias": {"web_search": "enable", "search_provider": "searxng"},
            },
        ),
        (VIDEO, {"alias": {"max_output_tokens": 100}}),
        (Capabilities(), {"alias": {"max_output_tokens": 100}, "codex": True}),
        (Capabilities(web_search=False), {"alias": {"web_search": "enable"}}),
        (Capabilities(efforts=("low",)), {"alias": {"reasoning_effort": "high"}}),
        (
            Capabilities(image_min_inputs=2, inputs=("image",), outputs=("image",)),
            {"features": {"image_references": False}},
        ),
        (VIDEO, {"media": "video", "limit": 511}),
        (Capabilities(usage=False), {"policy": Policy(budget=1)}),
        (IMAGE, {"features": {"image_generation": False}, "media": "image"}),
    ],
)
def test_conflicting_constraints_hide_unusable_routes(caps, options, monkeypatch):
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    assert profile(caps, **options) is None
