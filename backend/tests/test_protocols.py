import pytest
from protocols.output import OUTPUTS
from protocols.registry import ADAPTERS, Native, parse, paths
from settings import ANTHROPIC_BASE, OPENAI_BASE, Provider


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (OPENAI_BASE, ["responses", "responses/input_tokens"]),
        (ANTHROPIC_BASE, ["messages", "messages/count_tokens"]),
        ("https://custom.example/v1", ["responses"]),
    ],
)
def test_discovery_and_execution_agree(url, expected):
    provider = Provider(base_url=url)
    assert list(paths(provider)) == expected
    assert set(ADAPTERS) == set(OUTPUTS)
    for name in ADAPTERS:
        for count in (True, False):
            request = Native(name, {}, None, count)
            assert request.matches(provider) == (request.path in expected)


@pytest.mark.parametrize(
    "path", ["responses/count_tokens", "messages/input_tokens", "unknown", "responses/"]
)
def test_unknown_path(path):
    with pytest.raises(ValueError):
        parse({}, path, None)


def test_attempts_do_not_change_client_request():
    request, view = parse(
        {"input": "hi", "model": "original", "store": True}, "responses", None
    )
    for limit in (2, 8):
        assert request.outbound("target", limit) == {
            "model": "target",
            "input": "hi",
            "max_output_tokens": limit,
            "store": False,
        }
    assert (
        request.body["store"] and request.body["model"] == view["model"] == "original"
    )


def test_interleaved_streams_have_independent_state():
    first, second = OUTPUTS["messages"](), OUTPUTS["messages"]()
    first.event({"type": "message_start", "message": {}}, None)
    with pytest.raises(ValueError):
        second.event({"type": "message_stop"}, None)
    assert first.event({"type": "message_stop"}, None)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("messages", {"messages": "hi", "max_tokens": 2}),
        ("responses/input_tokens", {"input": "hi", "store": False}),
        (
            "messages/count_tokens",
            {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 2},
        ),
        ("responses", {"input": "hi", "thinking": {"type": "adaptive"}}),
    ],
)
def test_rejects_options_outside_protocol(path, body):
    with pytest.raises(ValueError):
        parse({"model": "m", **body}, path, None)
