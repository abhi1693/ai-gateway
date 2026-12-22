"""Native endpoints exercise the real token, routing and settlement paths."""

import json

import database as db
import httpx
import pytest
from costs.models import CostCall, CostPeriod
from fastapi.testclient import TestClient
from sqlmodel import select
from test_alias_execution import AUTH, make
from test_costs import budget
from test_routing import seed
from token_policy import Policy

OPENAI = "/v1/responses"
CLAUDE = "/v1/messages"
MSG = {
    "model": "b/m",
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 32,
}
RESP = {"model": "a/m", "input": "hi", "max_output_tokens": 32}
KEY = {"x-api-key": "air_test", "anthropic-version": "2026-10-21"}


async def setup_native(storage, policy=None, limit="0.1"):
    await seed(storage, policy or Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.config = {
            **ws.config,
            "providers": {
                key: {
                    "base_url": f"https://api.{provider}.com/v1",
                    "provider_id": provider,
                }
                for key, provider in [("a", "openai"), ("b", "anthropic")]
            },
        }
        s.add(budget(limit))


def output(claude):
    if claude:
        return {
            "id": "msg_1",
            "type": "message",
            "model": "m",
            "role": "assistant",
            "content": [{"type": "text", "text": "Hi"}],
            "usage": {"input_tokens": 3, "output_tokens": 2},
            "stop_reason": "end_turn",
            "stop_sequence": None,
        }
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "m",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Hi", "annotations": []}],
            }
        ],
        "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
    }


def events(claude):
    body = output(claude)
    if claude:
        return [
            {
                "type": "message_start",
                "message": {
                    **body,
                    "content": [],
                    "stop_reason": None,
                    "usage": {"input_tokens": 3, "output_tokens": 0},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Hi"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 2},
            },
            {"type": "message_stop"},
        ]
    return [
        {
            "type": "response.created",
            "response": {**body, "output": [], "status": "in_progress"},
            "sequence_number": 0,
        },
        {
            "type": "response.output_text.delta",
            "delta": "Hi",
            "output_index": 0,
            "content_index": 0,
            "item_id": "msg_1",
            "sequence_number": 1,
        },
        {"type": "response.completed", "response": body, "sequence_number": 2},
    ]


def upstream(request):
    if request.method == "GET":
        return httpx.Response(200, json={"data": [{"id": "m"}]})
    data = json.loads(request.content)
    assert data["model"] == "m"
    assert "air_test" not in str(request.headers)
    claude = request.url.host == "api.anthropic.com"
    if claude:
        assert (
            request.url.path == CLAUDE
            and request.headers["anthropic-version"] == "2026-10-21"
        )
        assert data["messages"] == MSG["messages"] and data["max_tokens"] == 32
    else:
        assert request.url.path == OPENAI and data["store"] is False
        assert data["input"] == "hi" and data["max_output_tokens"] == 32
    if data.get("stream"):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(
                f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events(claude)
            ),
        )
    return httpx.Response(200, json=output(claude))


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize(
    ("path", "data", "headers"), [(CLAUDE, MSG, KEY), (OPENAI, RESP, AUTH)]
)
async def test_native(storage, path, data, headers, stream):
    await setup_native(storage)
    with TestClient(make(storage, upstream)) as c:
        result = c.post(path, json={**data, "stream": stream}, headers=headers)
        assert result.status_code == 200, result.text
        if stream:
            assert [
                json.loads(l[6:])
                for l in result.text.splitlines()
                if l.startswith("data: ")
            ] == events(path == CLAUDE)
        else:
            assert result.json() == output(path == CLAUDE)
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        period = (await s.exec(select(CostPeriod))).one()
        assert row.success and row.tokens == 5
        assert period.spent == row.usd > 0 and period.reserved == 0


async def test_native_rejects_cross_provider_state_and_ambiguous_keys(storage):
    await setup_native(storage)
    with TestClient(
        make(storage, lambda _: pytest.fail("unexpected upstream request"))
    ) as c:
        for path, payload, headers, status in [
            (OPENAI, RESP, KEY, 401),
            (CLAUDE, MSG, {**KEY, **AUTH}, 401),
            (CLAUDE, {**MSG, "model": "a/m"}, AUTH, 400),
            (OPENAI, {**RESP, "model": "b/m"}, AUTH, 400),
            (OPENAI, {**RESP, "model": "test"}, AUTH, 400),
            (OPENAI, {**RESP, "previous_response_id": "resp_1"}, AUTH, 400),
            (OPENAI, {**RESP, "store": True}, AUTH, 400),
            (OPENAI, {**RESP, "tools": [{"type": "web_search"}]}, AUTH, 400),
            (CLAUDE, {**MSG, "tools": [{"type": "web_search_20250305"}]}, KEY, 400),
            (CLAUDE, MSG, {**KEY, "anthropic-version": "bad"}, 400),
            (
                CLAUDE,
                {
                    **MSG,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "hi",
                                    "cache_control": {"type": "ephemeral"},
                                }
                            ],
                        }
                    ],
                },
                KEY,
                400,
            ),
        ]:
            response = c.post(path, json=payload, headers=headers)
            assert response.status_code == status, response.text


@pytest.mark.parametrize("restricted", [False, True])
async def test_native_admission(storage, restricted):
    await setup_native(
        storage, Policy(aliases=["test"]) if restricted else Policy(), limit="0.000001"
    )

    def send(req):
        assert req.method == "GET"
        return upstream(req)

    with TestClient(make(storage, send)) as c:
        for path, body in ((CLAUDE, MSG), (OPENAI, RESP)):
            response = c.post(path, json=body, headers=AUTH)
            assert response.status_code == (403 if restricted else 429), response.text
            assert response.json()["error"]["code"] == (
                "alias_required" if restricted else "cost_budget_exhausted"
            )


async def test_native_error_redaction(storage):
    await setup_native(storage)

    def send(req):
        if req.method == "GET":
            return upstream(req)
        return httpx.Response(
            400, json={"error": {"message": "private prompt is too long"}}
        )

    with TestClient(make(storage, send)) as c:
        for path, body in ((CLAUDE, MSG), (OPENAI, RESP)):
            response = c.post(path, json=body, headers=AUTH)
            assert response.status_code == 400
            assert "private" not in response.text
            assert (
                response.json()["error"]["provider_error"]["code"]
                == "context_length_exceeded"
            )


async def test_native_stream_failure_redaction(storage):
    await setup_native(storage)

    def send(req):
        if req.method == "GET":
            return upstream(req)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text='event: error\ndata: {"type":"error","error":{"message":"private"}}\n\n',
        )

    with TestClient(make(storage, send)) as c:
        for path, body in ((CLAUDE, MSG), (OPENAI, RESP)):
            response = c.post(path, json={**body, "stream": True}, headers=AUTH)
            assert "event: error" in response.text and "private" not in response.text


@pytest.mark.parametrize("claude", [True, False])
async def test_native_image_and_tool_payload(storage, claude):
    from costs.models import CostBudget
    from test_image_inputs import SOURCE

    await setup_native(storage)
    async with db.AsyncSession(storage) as s, s.begin():
        cap = (await s.exec(select(CostBudget))).one()
        cap.mode = "track"
    schema = {"type": "object", "properties": {}}
    if claude:
        path = CLAUDE
        parts = [
            {"type": "text", "text": "hi"},
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": SOURCE.split(",")[1],
                },
            },
        ]
        payload = {
            **MSG,
            "system": "explain",
            "messages": [{"role": "user", "content": parts}],
            "tools": [{"name": "inspect", "input_schema": schema}],
        }
    else:
        path = OPENAI
        parts = [
            {"type": "input_text", "text": "hi"},
            {"type": "input_image", "image_url": SOURCE},
        ]
        payload = {
            **RESP,
            "instructions": "explain",
            "input": [{"role": "user", "content": parts}],
            "tools": [{"type": "function", "name": "inspect", "parameters": schema}],
            "store": False,
        }

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert json.loads(req.content) == {**payload, "model": "m"}
        return httpx.Response(200, json=output(claude))

    with TestClient(make(storage, send)) as c:
        resp = c.post(path, json=payload, headers=AUTH)
        assert resp.is_success, resp.text


async def test_official_sdk_clients(storage):
    import anthropic
    import httpx2
    import openai

    await setup_native(storage)
    with TestClient(make(storage, upstream)) as client:

        def handle(req):
            resp = client.request(
                req.method, req.url.path, headers=dict(req.headers), content=req.content
            )
            assert resp.status_code == 200, resp.text
            return httpx2.Response(
                200, headers=dict(resp.headers), content=resp.content
            )

        def sdk(cls, base):
            return cls(
                base_url=base,
                api_key="air_test",
                http_client=httpx2.Client(transport=httpx2.MockTransport(handle)),
                max_retries=0,
            )

        o = sdk(openai.OpenAI, "https://gw.test/v1")
        a = sdk(anthropic.Anthropic, "https://gw.test")
        oa = {"model": "a/m", "input": "hi", "max_output_tokens": 32}
        ca = {
            "model": "b/m",
            "max_tokens": 32,
            "messages": [{"role": "user", "content": "hi"}],
        }
        assert o.responses.create(**oa).output_text == "Hi"
        assert a.messages.create(**ca).content[0].text == "Hi"
        assert (
            list(o.responses.create(**oa, stream=True))[-1].response.output_text == "Hi"
        )
        with a.messages.stream(**ca) as stream:
            assert "".join(stream.text_stream) == "Hi"


async def test_native_provider_header_and_function_output(storage):
    await setup_native(storage)
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    inputs = [
        {"role": "user", "content": "hi"},
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "lookup",
            "arguments": "{}",
        },
        {"type": "function_call_output", "call_id": "call_1", "output": "done"},
    ]
    payload = {
        "model": "m",
        "input": inputs,
        "text": {"format": {"type": "json_schema", "name": "test", "schema": schema}},
    }

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert str(req.url) == "https://api.openai.com/v1/responses"
        wire = json.loads(req.content)
        assert wire["max_output_tokens"] > 0 and wire["store"] is False
        assert wire["input"] == inputs and wire["text"] == payload["text"]
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send)) as c:
        resp = c.post(OPENAI, json=payload, headers={**AUTH, "X-AI-Provider": "a"})
        assert resp.is_success, resp.text
