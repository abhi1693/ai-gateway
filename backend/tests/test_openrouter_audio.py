"""Offline stream assembly and rejection of incomplete provider responses."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from media import openrouter_audio
from observability.usage import Usage
from test_speech import PCM, wav


def stream(*events, done=True):
    lines = ["data: " + json.dumps(event) for event in events]
    if done:
        lines.append("data: [DONE]")
    return httpx.Response(200, content="\n\n".join(lines))


def chunk(delta, finish=None):
    return {"choices": [{"delta": delta, "finish_reason": finish}]}


async def test_stream_preserves_split_audio_transcript_text_and_usage():
    meter = SimpleNamespace(stats=Usage(), observation=Mock())
    data = base64.b64encode(PCM).decode()
    response = stream(
        chunk({"audio": {"transcript": "Hello ", "data": data[:13]}, "content": "a"}),
        chunk(
            {"audio": {"transcript": "world", "data": data[13:]}, "content": "b"},
            "stop",
        ),
        {
            "choices": [],
            "usage": {"prompt_tokens": 2, "completion_tokens": 4, "total_tokens": 6},
        },
    )
    result = await openrouter_audio.collect(response, "voice", meter)
    [choice] = result["choices"]
    assert choice["message"]["content"] == "ab"
    audio = choice["message"]["audio"]
    assert audio["transcript"] == "Hello world"
    assert base64.b64decode(audio["data"]) == wav()
    assert result["usage"]["total_tokens"] == 6
    assert meter.observation.token.call_count == 6


@pytest.mark.parametrize(
    "event",
    [
        {"error": {}},
        {"choices": []},
        {"choices": [{"index": 1}]},
        chunk({"refusal": "no"}),
        chunk({"tool_calls": [{}]}),
        chunk({}, "length"),
    ],
)
async def test_invalid_stream_choice(event):
    response = stream(event)
    with pytest.raises(ValueError):
        await openrouter_audio.collect(response, "voice", None)


@pytest.mark.parametrize("audio", ["bad", {"data": 42}, {"transcript": False}])
async def test_audio_requires_string_fields(audio):
    response = stream(chunk({"audio": audio}, "stop"))
    with pytest.raises(TypeError):
        await openrouter_audio.collect(response, "voice", None)


async def test_stop_and_done_are_both_required():
    stopped = chunk({"content": "text"}, "stop")
    for response in (
        stream(stopped, done=False),
        stream(chunk({})),
        stream(stopped, stopped),
    ):
        with pytest.raises(ValueError):
            await openrouter_audio.collect(response, "voice", None)
    body = await openrouter_audio.collect(stream(stopped), "voice", None)
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "text"}
