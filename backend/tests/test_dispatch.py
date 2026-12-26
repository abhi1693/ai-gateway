"""No upstream generation may precede preparation and credential checks."""

import json
import ssl
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock

import httpx
import pytest
from completion_pipeline import counting, dispatch
from completion_pipeline.admission import CallAdmission
from config.settings import FeatureFlags, FeaturePolicy
from fastapi import Request
from identity.token_policy import Policy
from inference import routing, searxng
from inference.completions import Admission
from protocols.registry import Native
from providers import Capabilities
from providers.upstream import ProviderCall
from storage import database as db
from test_rate_window import meter_for
from test_routing import DATA, config, seed


def dispatcher(caps=None, credentials=None):
    caps = caps or Capabilities()
    cfg = config()
    return dispatch.ProviderDispatch(
        cfg=cfg,
        pool=None,
        bindings={
            "a": (
                "https://a.example/v1/chat/completions",
                credentials or {},
                ssl.create_default_context(),
                "max_tokens",
            )
        },
        support_for=lambda *_: caps,
        batch_supported=lambda *_: False,
        default_policy=FeaturePolicy(),
        calls=CallAdmission(cfg, {}, routing.Snapshots()),
        transport=None,
    )


def rejected(response, status, code):
    assert response.status_code == status
    assert json.loads(response.body)["error"]["code"] == code


@pytest.mark.parametrize("specialist", [False, True])
async def test_unavailable_refresh_does_not_disclose_credentials_or_start_inference(
    specialist,
):
    credentials = AsyncMock(side_effect=httpx.ReadTimeout("private"))
    provider = dispatcher(credentials=credentials)
    data = {**DATA, "_moderation": "text"} if specialist else dict(DATA)
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", None, None, stack)
        result = await provider.prepare(
            call, "a", "a", data, provider.cfg.projects["app"], False
        )
    rejected(result, 503, "provider_credentials_unavailable")
    credentials.assert_awaited_once()
    assert b"private" not in result.body


async def test_missing_worker_pool_reports_unavailability_before_reservation():
    provider = dispatcher()
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", None, None, stack)
        result = await provider.prepare(
            call, "codex", "member", DATA, provider.cfg.projects["app"], False
        )
    rejected(result, 503, "codex_unavailable")


@pytest.mark.parametrize(
    "openai,reason",
    [(True, "unsupported_openai_search_request"), (False, "unsupported_grok_request")],
)
async def test_untranslatable_response_search_returns_the_provider_error(
    openai, reason
):
    caps = Capabilities(protocol="responses", responses_search=openai)
    result = await dispatcher(caps).prepare_http(
        "a",
        {**DATA, "stop": ["done"], "web_search_options": {}},
        512,
        decision=False,
        delivery=None,
    )
    rejected(result, 400, reason)


async def test_audio_transport_uses_pcm_without_changing_the_requested_wav():
    provider = dispatcher(Capabilities(pcm_audio=True))
    original = {**DATA, "audio": {"voice": "echo", "format": "wav"}}
    prepared = await provider.prepare_http(
        "a", original, 512, decision=False, delivery=None
    )
    assert prepared.data["audio"] == {"voice": "echo", "format": "pcm16"}
    assert prepared.data["stream"]
    assert prepared.include_usage
    assert original["audio"]["format"] == "wav"
    assert "stream" not in original


@pytest.mark.parametrize("protocol", ["chat", "video"])
async def test_counting_falls_back_locally_if_translation_would_lose_information(
    protocol,
):
    provider = dispatcher(Capabilities(protocol=protocol))
    data = {**DATA, "messages": [{"role": "user", "content": "hi", "name": "tester"}]}
    http = await provider.prepare_http("a", data, 512, decision=False, delivery=None)

    def unexpected(request):
        pytest.fail("No count request can represent the supplied input")

    result = await counting.count_input(
        http, data, {}, provider.cfg.providers["a"], httpx.MockTransport(unexpected)
    )
    assert result is None


def test_native_reasoning_and_unsupported_batch_requests_are_denied_early():
    provider = dispatcher()
    provider.cfg.features["a"] = FeaturePolicy(
        defaults=FeatureFlags(reasoning_effort=False)
    )
    native = Native("messages", {"thinking": {"type": "adaptive"}}, None)
    for scope, status, code in [
        ({"native_request": native}, 403, "reasoning_effort_disabled"),
        ({"batch_job": True}, 400, "batch_unsupported"),
    ]:
        request = Request({"type": "http", **scope})
        result = provider.validate(
            request, provider.cfg.projects["app"], None, DATA, "a", False, None
        )
        rejected(result, status, code)


async def test_missing_search_query_releases_the_provider_slot(monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "https://search.test")
    provider = dispatcher()
    admission = Admission()
    data = {**DATA, "web_search_options": dict(searxng.OPTION)}
    async with AsyncExitStack() as stack:
        result = await provider.execute(
            Request({"type": "http"}),
            provider.cfg.projects["app"],
            None,
            admission,
            data,
            "a",
            stack,
        )
    rejected(result, 400, "search_query_required")
    assert admission.providers["a"] == 0


async def test_revoked_token_cannot_use_results_received_during_search(
    storage, monkeypatch
):
    await seed(storage, Policy())
    meter = await meter_for(storage)

    async def searched(query):
        async with db.AsyncSession(storage) as session, session.begin():
            token = await session.get(db.ApiToken, meter.digest)
            await session.delete(token)
        return [{"title": "Example", "url": "https://example.org/"}]

    monkeypatch.setattr(searxng, "search", searched)
    result = await dispatch._retrieve_search(
        {"search_query": "private", "include_query": False}, None, meter
    )
    rejected(result, 401, "invalid_api_key")
    assert meter.operations == {"searxng": "search"}
    assert "query" not in meter.searxng


async def test_busy_provider_preserves_existing_reservations():
    provider = dispatcher()
    admission = Admission()
    limit = provider.cfg.providers["a"].concurrency
    admission.providers["a"] = limit
    async with AsyncExitStack() as stack:
        result = await provider.execute(
            Request({"type": "http"}),
            provider.cfg.projects["app"],
            None,
            admission,
            DATA,
            "a",
            stack,
        )
    rejected(result, 429, "provider_busy")
    assert admission.providers["a"] == limit
