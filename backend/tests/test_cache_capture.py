"""Eligibility for replay and prompt caching, independent of the cache driver."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from caching import delivery, prompt
from caching.config import Connection
from caching.policy import CacheSettings, Defaults, resolve
from config.settings import OPENAI_BASE, OPENROUTER_BASE, CachePolicy, Provider
from pydantic import ValidationError

RUN = SimpleNamespace(schemas=(), alias=None, json_object=False, messages=[])
SCHEMA = {
    "type": "object",
    "required": ["answer"],
    "properties": {"answer": {"type": "integer"}},
}


def frame(index=0, text="ok", reason="stop"):
    choice = {"index": index, "delta": {"content": text}, "finish_reason": reason}
    return b"data: " + json.dumps({"choices": [choice]}).encode() + b"\n\n"


def capture_stream(*frames):
    capture = delivery.Capture(True, limit=65536)
    for part in frames:
        capture.feed(part, lambda _: True)
    return capture


@pytest.mark.parametrize(
    "frames",
    [
        [frame(reason="length")],
        [frame(), delivery.DONE, frame()],
        [frame(reason=None)],
        [frame(), frame()],
        [frame(0), frame(1, reason=None)],
        [frame(text={"private": True})],
        [frame(text=["private"])],
        [frame(index=[])],
        [frame(index=-1)],
        [frame(index=True)],
        [frame(index="0")],
    ],
)
def test_invalid_stream_cannot_be_replayed(frames):
    capture = capture_stream(*frames, delivery.DONE)
    assert not capture.valid(RUN, None)


def test_schema_applies_to_every_complete_choice_after_interleaving():
    start = frame(0, '{"answer":', None)
    second = frame(1, '{"answer":2}')
    complete = capture_stream(start, second, frame(0, "1}"), delivery.DONE)
    assert complete.valid(RUN, SCHEMA)
    invalid = capture_stream(start, frame(1, "{}"), frame(0, "1}"), delivery.DONE)
    assert not invalid.valid(RUN, SCHEMA)


def test_capture_discards_rejected_data_and_does_not_reserve_again():
    reserve = Mock(return_value=False)
    capture = delivery.Capture(True, 1024)
    capture.feed(b"", reserve)
    reserve.assert_not_called()
    capture.feed(frame(), reserve)
    capture.feed(frame(), reserve)
    capture.feed(delivery.DONE, reserve)
    reserve.assert_called_once()
    assert capture.frames == []
    assert not capture.valid(RUN, None)


def test_unknown_record_version_is_not_replayed():
    future = delivery.pack({"version": 2}, "key", 1, "test")
    with pytest.raises(ValueError, match="invalid_cache_version"):
        delivery.unpack(future, "key", "test")


@pytest.mark.parametrize(
    "override,expected",
    [
        ("off", (False, False)),
        ("opt_in", (True, True)),
        ("on", (True, True)),
    ],
)
def test_nested_route_cannot_restore_downgraded_cache_policy(override, expected):
    entry = CachePolicy(
        response={"policy": "on"},
        prompt={"policy": "on", "allow_explicit_writes": True},
    )
    child = CachePolicy(
        prompt={"policy": "off"}, response={"mode": "deduplicate", "ttl_seconds": 23}
    )
    operator = CacheSettings(
        response_cache_policy=override, prompt_cache_policy=override
    )
    enabled = resolve(operator, Defaults(), Defaults(), entry)
    assert enabled.response == expected[0]
    assert enabled.writes == expected[1]
    restricted = resolve(operator, entry=entry, children=[child, entry], ttl=60)
    assert restricted.response == expected[0]
    assert restricted.mode == "deduplicate"
    assert restricted.ttl_seconds == 23
    assert not restricted.prompt
    assert not restricted.writes


def test_cache_name_cannot_embed_a_control_character():
    with pytest.raises(ValidationError, match="Invalid cache name"):
        Connection(name="first\nsecond")


@pytest.mark.parametrize(
    "name,allowed",
    [
        ("gpt-4o-mini", True),
        ("gpt-4.1-2025-04-14", True),
        ("gpt-5.1-pro", True),
        ("gpt-6-nano-2026-01-01", True),
        ("o1", True),
        ("o3-mini", True),
        ("o4-mini-2025-04-16", True),
        ("o2", False),
        ("gpt-4", False),
        ("gpt-4o-mini-2025", False),
        ("o4-mini-test", False),
        ("gpt-5.1-chat", False),
        ("gpt-5-2026-01-01-2026-01-01", False),
        ("gpt-6\n", False),
        ("other/gpt-5", False),
    ],
)
def test_openai_prompt_hints_require_an_exact_model_and_provider(name, allowed):
    adapter = prompt.OpenAI()
    assert adapter.supports(Provider(base_url=OPENAI_BASE), name) is allowed
    assert not adapter.supports(Provider(base_url=OPENROUTER_BASE), name)


@pytest.mark.parametrize("run", [None, SimpleNamespace(project=None, reuse=None)])
async def test_missing_run_or_policy_cannot_opt_into_prompt_caching(run):
    meter = SimpleNamespace(run=run, connection="a", role="answer")
    provider = Provider(base_url=OPENROUTER_BASE)
    original = {"model": "model", "messages": []}
    wire, headers, cost = await prompt.prepare(
        provider, "chat", meter, {}, original, original, {}
    )
    assert wire == original
    assert cost == original
    assert headers == {"X-OpenRouter-Cache": "false"}
    hint = prompt.plan(prompt.OpenRouter(), provider, meter, {}, original)
    assert hint.kind == "none"
    assert hint.reason == "unsupported_target"
    assert not prompt.write_covered(meter, {}, original, "openrouter")


@pytest.mark.parametrize("index", [-1, True, "0", []])
def test_invalid_choice_index_also_blocks_non_streaming_replay(index):
    capture = delivery.Capture(False, 1024)
    choice = {
        "index": index,
        "message": {"role": "assistant", "content": "ok"},
        "finish_reason": "stop",
    }
    capture.feed(json.dumps({"choices": [choice]}).encode(), lambda _: True)
    assert not capture.valid(RUN, None)
