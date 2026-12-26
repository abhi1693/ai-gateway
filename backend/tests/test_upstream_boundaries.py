"""Translate upstream failures without accepting unreadable or unmetered output."""

import base64
import json
import ssl
from contextlib import AsyncExitStack
from types import SimpleNamespace

import httpx
import pytest
from identity.token_policy import Policy
from inference.pool import Pool
from media.content_files import Delivery
from providers.upstream import ProviderCall
from test_dispatch import rejected
from test_openrouter_audio import chunk, stream
from test_rate_window import meter_for
from test_routing import DATA, seed
from test_speech import PCM, wav


@pytest.fixture
async def meter(storage):
    await seed(storage, Policy())
    return await meter_for(storage)


async def receive(call, upstream, data=None, *, image=None):
    return await call.receive(
        upstream, data or {}, False, "chat", False, False, image, False
    )


async def test_unmetered_empty_alias_answer_is_never_delivered():
    run = SimpleNamespace(alias=True)
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", None, run, stack)
        rejected(await call.result({"choices": []}), 502, "invalid_provider_response")


@pytest.mark.parametrize("streamed", [False, True])
async def test_batch_requires_authorized_meter_and_cannot_stream(streamed):
    def unexpected(request):
        pytest.fail("Unapproved batch contacted the provider")

    run = SimpleNamespace(batch=True)
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", None, run, stack)
        response = await call._send_http(
            {**DATA, "stream": streamed},
            url="https://offline.invalid/chat",
            headers={},
            transport=httpx.MockTransport(unexpected),
            tls=ssl.create_default_context(),
            decision=False,
            protocol="chat",
            openai=True,
            include_usage=False,
            hide_usage=False,
        )
    if streamed:
        rejected(response, 400, "batch_unsupported")
    else:
        rejected(response, 503, "configuration_unavailable")


@pytest.mark.parametrize("blocked", [False, True])
async def test_rejected_media_never_counts_as_success(meter, blocked):
    message = {"content": "answer"}
    if blocked:
        message["images"] = [{"url": "private"}]
    async with AsyncExitStack() as stack:
        call = ProviderCall(
            "m", meter, None, stack, delivery=Delivery(None, "image", None, None)
        )
        if blocked:
            call.blocked_image = "image_output_disabled"
        meter.observation.success = True
        response = await call.result({"choices": [{"message": message}]})
    status = 403 if blocked else 502
    rejected(
        response, status, "image_output_disabled" if blocked else "image_output_missing"
    )
    assert meter.observation.status == status
    assert not meter.observation.success
    assert b"private" not in response.body


async def test_missing_generated_image_is_a_provider_failure(meter):
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", meter, None, stack)
        meter.observation.success = True
        result = await receive(
            call, httpx.Response(200, json={"data": []}), image="openai"
        )
    rejected(result, 502, "image_output_missing")
    assert not meter.observation.success
    assert meter.observation.status == 502


async def test_model_removed_before_or_after_codex_preparation_is_unavailable(meter):
    pool = Pool([], None, False)
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", meter, None, stack)
        rejected(
            await call.prepare_codex(DATA, pool, "missing"),
            503,
            "codex_model_not_listed",
        )
        rejected(
            await call.codex(DATA, pool, "missing", None, {}),
            503,
            "codex_model_not_listed",
        )
    assert not meter.sent


@pytest.mark.parametrize(
    "status,headers,body,streamed,error",
    [
        (600, {}, b"", False, "invalid_provider_response"),
        (200, {"content-encoding": "private"}, b"", False, "unexpected_encoding"),
        (
            200,
            {"content-type": "text/html"},
            b"private",
            False,
            "invalid_provider_response",
        ),
        (
            200,
            {"content-type": "application/json"},
            b'{"choices":[{"message":{"content":"private"}}]}',
            True,
            "invalid_provider_stream",
        ),
    ],
)
async def test_invalid_http_envelopes_are_not_forwarded(
    meter, status, headers, body, streamed, error
):
    upstream = httpx.Response(status, headers=headers, content=body)
    async with AsyncExitStack() as stack:
        response = await receive(
            ProviderCall("m", meter, None, stack), upstream, {"stream": streamed}
        )
    rejected(response, 502, error)
    assert b"private" not in response.body
    if headers.get("content-type"):
        assert meter.observation.failure == "invalid_response"


async def test_pcm_requires_event_stream_and_returns_wav():
    options = {"audio": {"format": "pcm16"}}
    data = base64.b64encode(PCM).decode()
    reply = stream(
        chunk(
            {"audio": {"data": data, "transcript": "spoken"}, "content": "text"}, "stop"
        )
    )
    reply.headers["content-type"] = "text/event-stream"
    async with AsyncExitStack() as stack:
        call = ProviderCall("voice", None, None, stack)
        bad = await receive(call, httpx.Response(200, json={}), options)
        rejected(bad, 502, "invalid_provider_stream")
        result = await receive(call, reply, options)
    assert result.status_code == 200
    answer = json.loads(result.body)["choices"][0]["message"]
    assert answer["content"] == "text"
    assert answer["audio"]["transcript"] == "spoken"
    assert base64.b64decode(answer["audio"]["data"]) == wav()


@pytest.mark.parametrize("content, valid", [('{"ok":true}', True), ("[]", False)])
async def test_inline_trace_records_structured_validity_without_retaining_content(
    meter, content, valid
):
    meter.observation.structured = True
    run = SimpleNamespace(trace=True, buffered=False, alias=None)
    body = {"model": "m", "choices": [{"message": {"content": content}}]}
    async with AsyncExitStack() as stack:
        result = await ProviderCall("m", meter, run, stack).result(body)
    assert result.status_code == 200
    assert meter.observation.valid is valid
    assert meter.observation.content is None
