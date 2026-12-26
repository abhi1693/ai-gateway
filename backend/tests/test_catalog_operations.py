"""Catalog pages publish only usable models and consistent operation metadata."""

import json

import httpx
import pytest
from config.settings import OPENAI_BASE, Provider
from providers import GROK_PROXY, catalog, definition
from providers.embedding import vector_response
from providers.registry import catalog_adapter
from providers.transport import CatalogError, collect_pages

CUSTOM = Provider(base_url="https://custom.example/v1")
ADAPTER = definition(CUSTOM.base_url)


@pytest.mark.parametrize("data", [[], {"data": {}}, {"data": [{"id": False}]}])
def test_compatible_pages_reject_invalid_shapes(data):
    with pytest.raises(TypeError):
        ADAPTER.parse_page(data, CUSTOM, {}, {})


@pytest.mark.parametrize("data", [[], {"models": "not a list"}])
def test_decision_pages_require_an_explicit_model_list(data):
    adapter = definition(CUSTOM.base_url, "typesafe")
    with pytest.raises(TypeError):
        adapter.parse_page(data, CUSTOM, {}, {})


def test_subscription_requires_a_model_list():
    provider = Provider(base_url=GROK_PROXY, oauth="xai")
    adapter = catalog_adapter(provider)
    with pytest.raises(TypeError):
        adapter.parse_page({"models": None}, provider, {}, {})


@pytest.mark.parametrize(
    "page",
    [
        {"data": [], "has_more": True},
        {"data": [{"id": "first", "context_window": 12}], "has_more": True},
    ],
)
async def test_incomplete_catalog_cannot_publish_partial_facts(page):
    facts = {"previous": {"context": 42}}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=page))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ValueError):
            await ADAPTER.list_models(client, CUSTOM, facts=facts)
    assert facts == {"previous": {"context": 42}}


async def test_catalog_pagination_stops_even_for_unique_cursors():
    cursors = []

    async def fetch(cursor):
        cursors.append(cursor)
        return {}, str(len(cursors))

    with pytest.raises(ValueError):
        await collect_pages(fetch)
    assert len(cursors) == 100


def test_dedicated_audio_and_ranking_models_publish_only_supported_operations():
    data = {
        "data": [
            {"id": "hidden", "type": "transcription", "active": False},
            {"id": "rank", "type": "reranking"},
            {
                "id": "judge",
                "type": "moderation",
                "input_modalities": ["text", "image"],
            },
            {
                "id": "unsupported",
                "type": "speech",
                "response_formats": ["unsupported"],
            },
            {
                "id": "voice",
                "output_modalities": [
                    {"type": "speech", "voices": [{"voice_id": "alto"}]}
                ],
            },
            {"id": "transcribe", "output_modalities": ["transcription"]},
            {"id": "translate", "capabilities": {"audio_translation": True}},
        ]
    }
    caps, facts = {}, {}
    page = ADAPTER.parse_page(data, CUSTOM, caps, facts)
    assert [row["id"] for row in page["data"]] == [
        "rank",
        "judge",
        "voice",
        "transcribe",
        "translate",
    ]
    assert (
        set(caps) == set(facts) == {"rank", "judge", "voice", "transcribe", "translate"}
    )
    assert caps["rank"].protocol == "rerank"
    assert caps["judge"].moderation == ("text", "image")
    assert caps["voice"].speech_voices == ("alto",)
    assert facts["voice"]["input_text"]
    assert facts["voice"]["output_audio"]
    assert facts["transcribe"]["input_audio"]
    assert facts["transcribe"]["output_text"]
    assert caps["transcribe"].transcription
    assert not caps["transcribe"].translation
    assert caps["translate"].translation
    assert not caps["translate"].transcription


def test_combined_chat_operations_keep_their_routes_and_explicit_limits():
    caps, facts = {}, {}
    row = {
        "id": "multi",
        "supported_endpoints": [
            "/v1/rerank",
            "/v1/moderations",
            "/v1/audio/transcriptions",
            "/v1/audio/translations",
            "/v1/embeddings",
            "/v1/audio/speech",
        ],
        "supportsChat": True,
        "supported_reasoning_efforts": ["low", "high"],
        "response_formats": ["wav"],
    }
    page = ADAPTER.parse_page({"data": [row]}, CUSTOM, caps, facts)
    assert page["data"] == [{"id": "multi"}]
    model = caps["multi"]
    assert model.protocol == "chat"
    assert model.rerank
    assert model.moderation == ("text",)
    assert model.transcription
    assert model.translation
    assert model.embeddings
    assert model.speech.speech_formats == ("wav",)
    assert facts["multi"]["reasoning_efforts"] == ["low", "high"]


def test_hosted_video_depends_on_the_connection_setting():
    adapter = definition(OPENAI_BASE)
    row = {"id": "gpt-5", "capabilities": {"hosted_shell": True}}
    for enabled in (False, True):
        provider = Provider(base_url=OPENAI_BASE, video_generation=enabled)
        facts = {}
        adapter.parse_page({"data": [row]}, provider, {}, facts)
        assert bool(facts["gpt-5"].get("output_video")) is enabled
    assert adapter.capabilities(row).video is None


def test_voice_ids_are_unique_printable_and_bounded():
    entries = [{"name": "one"}, "one", "bad\n", None, " ", {"id": "two"}]
    entries.extend(f"v{i}" for i in range(300))
    voices = ADAPTER.voice_ids({"id": "speech"}, {}, {"voice": {"enum": entries}})
    assert voices == ("one", "two", *(f"v{i}" for i in range(254)))


async def test_unsupported_audio_content_is_rejected_and_diarization_is_automatic():
    with pytest.raises(ValueError):
        await ADAPTER.speech_audio(b"data", "text/html", "mp3", None)
    body = {"model": "gpt-4o-transcribe-diarize"}
    provider = Provider(base_url=OPENAI_BASE)
    url, request = definition(OPENAI_BASE).transcription_request(provider, body)
    assert url.endswith("/audio/transcriptions")
    assert request["chunking_strategy"] == "auto"
    assert "chunking_strategy" not in body


@pytest.mark.parametrize(
    "purpose", ["speech", "transcriptions", "translations", "rerank"]
)
async def test_no_dedicated_catalog_is_reported_without_falling_back_to_chat(purpose):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected discovery"))
    ) as client:
        arguments = [client, CUSTOM]
        if purpose == "speech":
            arguments.append({})
        discover = getattr(ADAPTER, "list_" + purpose)
        with pytest.raises(CatalogError):
            await discover(*arguments)


def test_embedding_vectors_must_be_an_array():
    with pytest.raises(TypeError):
        vector_response({"bad": "data"}, 1)


async def test_supplemental_vectors_are_not_inferred_from_chat():
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"data": [{"id": "chat"}]})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        assert await ADAPTER.list_embeddings(client, CUSTOM) == {}


@pytest.mark.parametrize(
    "urls",
    [
        {"vllm": OPENAI_BASE},
        {"vllm": "http://local:8000/v1", "ollama": "http://local:8000/v1"},
    ],
)
def test_local_catalog_overrides_cannot_shadow_another_connection(urls, monkeypatch):
    monkeypatch.setenv("LOCAL_PROVIDER_URLS", json.dumps(urls))
    with pytest.raises(ValueError):
        catalog()


def test_transcription_flags_do_not_imply_translation_or_voice_generation():
    row = {"id": "asr", "capabilities": {"speech_to_text": True}}
    caps = {}
    ADAPTER.parse_page({"data": [row]}, CUSTOM, caps, None)
    assert caps["asr"].protocol == "transcription"
    assert not caps["asr"].translation
    assert caps["asr"].speech is None
