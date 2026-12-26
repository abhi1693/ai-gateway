"""Supplemental catalogs can enrich visible models but cannot confer access."""

import json

import httpx
import pytest
from config.settings import OPENROUTER_BASE, Provider
from providers import definition
from providers.gemini import Gemini
from providers.ollama import Ollama
from providers.transport import CatalogError
from providers.vllm import VLLM

GOOGLE = Gemini()
PAGE = {"data": [{"id": "chat"}]}


@pytest.mark.parametrize(
    "body",
    [
        {"status": "pending"},
        {"status": "completed", "steps": []},
        {
            "status": "completed",
            "steps": [
                {"type": "model_output", "content": [{"type": "text", "text": 1}]}
            ],
        },
        {"status": "completed", "steps": [{}]},
    ],
)
def test_transcription_requires_a_complete_text_result(body):
    with pytest.raises(ValueError):
        GOOGLE.transcript(body)


def test_speech_preserves_bearer_authorization_for_oauth():
    provider = Provider(base_url=GOOGLE.url, oauth="gemini")
    headers = {"Authorization": "Bearer synthetic"}
    assert GOOGLE.speech_headers(provider, headers) == {
        "Authorization": "Bearer synthetic"
    }


@pytest.mark.parametrize(
    ("mime", "candidate"),
    [
        ("audio/wav", {}),
        ("application/json", {"finishReason": "SAFETY"}),
        (
            "application/json",
            {
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"inlineData": {"mimeType": "text/plain", "data": "private"}}
                    ]
                },
            },
        ),
        ("application/json", {"finishReason": "STOP", "content": {}}),
    ],
)
async def test_speech_requires_complete_pcm_audio(mime, candidate):
    raw = json.dumps({"candidates": [candidate]}).encode()
    with pytest.raises(ValueError):
        await GOOGLE.speech_audio(raw, mime, "wav", None)


@pytest.mark.parametrize(
    ("reason", "exc"),
    [("API_KEY_INVALID", CatalogError), ("OTHER", httpx.HTTPStatusError)],
)
async def test_access_errors_do_not_include_private_provider_details(reason, exc):
    body = {"error": {"details": [{"reason": reason}], "message": "private"}}
    response = httpx.Response(403, request=httpx.Request("GET", GOOGLE.url), json=body)
    with pytest.raises(exc) as denied:
        await GOOGLE.check_access(response)
    assert "private" not in str(denied.value)


async def test_google_pagination_enriches_only_listed_ids_and_keeps_oauth():
    provider = Provider(base_url=GOOGLE.url, oauth="gemini")

    def respond(request):
        assert request.headers["authorization"] == "Bearer synthetic"
        assert "x-goog-api-key" not in request.headers
        if request.url.path.endswith("/openai/models"):
            return httpx.Response(200, json=PAGE)
        if "pageToken" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "models": [{"name": "models/other", "inputTokenLimit": 30}],
                    "nextPageToken": "more",
                },
            )
        assert request.url.params["pageToken"] == "more"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/chat",
                        "inputTokenLimit": True,
                        "outputTokenLimit": 400,
                        "supportedGenerationMethods": ["embedContent"],
                    }
                ]
            },
        )

    facts = {}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        headers={"authorization": "Bearer synthetic"},
    ) as client:
        models = await GOOGLE.list_models(client, provider, facts=facts)
        assert await GOOGLE.supplemental_vectors(client, provider, models) == {"chat"}
    assert set(models) == set(facts) == {"chat"}
    assert "input" not in facts["chat"]
    assert facts["chat"]["output"] == 400


@pytest.mark.parametrize(
    ("adapter", "status"),
    [(GOOGLE, 403), (GOOGLE, 200), (VLLM(), 403), (definition(OPENROUTER_BASE), 403)],
)
async def test_unavailable_optional_metadata_does_not_hide_chat(adapter, status):
    provider = Provider(base_url=adapter.url, allow_private_http=adapter.local)

    def respond(request):
        if request.url.path.endswith(("/models/user", "/openai/models", "/v1/models")):
            return httpx.Response(200, json=PAGE)
        return httpx.Response(status, json=[])

    facts = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        models = await adapter.list_models(client, provider, facts=facts)
    assert set(models) == set(facts) == {"chat"}
    assert not facts["chat"].get("output_embedding")


async def test_openrouter_dedicated_catalogs_skip_inactive_models():
    adapter = definition(OPENROUTER_BASE)
    provider = Provider(base_url=OPENROUTER_BASE)
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200, json={"data": [{"id": "inactive", "active": False}]}
        )
    )
    facts, caps = {}, {}
    async with httpx.AsyncClient(transport=transport) as client:
        assert await adapter.list_speech(client, provider, caps, facts) == {}
        assert await adapter.list_embeddings(client, provider, facts) == {}
    assert not caps
    assert not facts


@pytest.mark.parametrize("schema", [{}, {"paths": {"/v1/rerank": {"post": {}}}}, []])
async def test_single_purpose_vllm_requires_a_verified_endpoint(schema):
    adapter = VLLM()
    provider = Provider(base_url=adapter.url, allow_private_http=True)

    def respond(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=PAGE)
        return httpx.Response(200, json=schema)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        found = await adapter.list_rerank(client, provider)
        assert list(found) == (["chat"] if schema else [])
        assert await adapter.list_speech(client, provider, {}) == {}


@pytest.mark.parametrize("response", [[], {"capabilities": ["embedding"]}])
async def test_local_embedding_metadata_stays_scoped_to_advertised_models(response):
    adapter = Ollama()
    provider = Provider(base_url=adapter.url, allow_private_http=True)

    def respond(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=PAGE)
        assert json.loads(request.content) == {"model": "chat"}
        return httpx.Response(200, json=response)

    facts = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        await adapter.list_models(client, provider, facts=facts)
    assert bool(facts["chat"].get("output_embedding")) == bool(response)


def test_ollama_compatible_urls_use_standard_embeddings_without_native_metadata():
    adapter = Ollama()
    provider = Provider(base_url="https://example.org/custom")
    data = {"model": "embed", "input": "hello"}
    assert adapter.embedding_request(provider, data) == (
        provider.base_url + "/embeddings",
        data,
    )
    result = {"data": [{"embedding": [0.1]}]}
    assert adapter.embedding_response(result) == result
