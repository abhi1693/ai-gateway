"""Native endpoints exercise the real token, routing and settlement paths."""

import json

import httpx
import pytest
from costs.models import CostCall, CostPeriod
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from sqlmodel import select
from storage import database as db
from test_alias_execution import AUTH, make
from test_costs import budget
from test_routing import seed

OPENAI = "/v1/responses"
CLAUDE = "/v1/messages"
MSG = {
    "model": "b/m",
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 32,
}
RESP = {"model": "a/m", "input": "hi", "max_output_tokens": 32}
ANTHROPIC_COUNT = CLAUDE + "/count_tokens"
OPENAI_COUNT = OPENAI + "/input_tokens"
COUNT_MSG = {"model": "b/m", "messages": MSG["messages"]}
COUNT_RESP = {"model": "a/m", "input": "hi"}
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
    if request.url.path == ANTHROPIC_COUNT:
        assert claude
        assert request.headers["anthropic-version"] == "2026-10-21"
        assert data == {**COUNT_MSG, "model": "m"}
        return httpx.Response(200, json={"input_tokens": 7})
    if request.url.path == OPENAI_COUNT:
        assert request.url.host == "api.openai.com"
        assert data == {**COUNT_RESP, "model": "m"}
        return httpx.Response(
            200, json={"object": "response.input_tokens", "input_tokens": 11}
        )
    if claude:
        assert request.url.path == CLAUDE
        assert request.headers["anthropic-version"] == "2026-10-21"
        assert data["messages"] in (
            MSG["messages"],
            [{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
        )
        assert data["max_tokens"] == 32
    else:
        assert request.url.path == OPENAI
        assert data["store"] is False
        assert data["input"] == "hi"
        assert data["max_output_tokens"] == 32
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
                json.loads(line[6:])
                for line in result.text.splitlines()
                if line.startswith("data: ")
            ] == events(path == CLAUDE)
        else:
            assert result.json() == output(path == CLAUDE)
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        period = (await s.exec(select(CostPeriod))).one()
        assert row.success
        assert row.tokens == 5
        assert period.spent == row.usd > 0
        assert period.reserved == 0


async def test_native_rejects_cross_provider_state_and_ambiguous_keys(storage):
    await setup_native(storage)
    with TestClient(
        make(storage, lambda _: pytest.fail("unexpected upstream request"))
    ) as c:
        for path, payload, headers, status in [
            (OPENAI, RESP, KEY, 401),
            (CLAUDE, MSG, {**KEY, **AUTH}, 401),
            (CLAUDE, {**MSG, "model": "a/m"}, AUTH, 400),
            (OPENAI, {**RESP, "previous_response_id": "resp_1"}, AUTH, 400),
            (OPENAI, {**RESP, "store": "true"}, AUTH, 400),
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
        for path, body in (
            (CLAUDE, MSG),
            (OPENAI, RESP),
            (OPENAI, {**RESP, "model": "b/m"}),
        ):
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
            assert "event: error" in response.text
            assert "private" not in response.text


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
        assert o.responses.input_tokens.count(**COUNT_RESP).input_tokens == 11
        assert a.messages.count_tokens(**COUNT_MSG).input_tokens == 7
        assert o.responses.create(**oa).output_text == "Hi"
        saved = o.responses.create(**oa, store=True)
        assert o.responses.retrieve(saved.id).output_text == "Hi"
        o.responses.delete(saved.id)
        assert a.messages.create(**ca).content[0].text == "Hi"
        assert (
            list(o.responses.create(**oa, stream=True))[-1].response.output_text == "Hi"
        )
        with o.responses.stream(**{**oa, "model": "b/m"}) as stream:
            assert stream.get_final_response().output_text == "Hi"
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
        assert wire["max_output_tokens"] > 0
        assert wire["store"] is False
        assert wire["input"] == inputs
        assert wire["text"] == payload["text"]
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send)) as c:
        resp = c.post(OPENAI, json=payload, headers={**AUTH, "X-AI-Provider": "a"})
        assert resp.is_success, resp.text


async def test_counts_consume_rate_slots_without_generation_holds(storage):
    await setup_native(storage, Policy(rpm=2, budget=1), limit="0.000001")
    with TestClient(make(storage, upstream)) as client:
        a = client.post(ANTHROPIC_COUNT, json=COUNT_MSG, headers=KEY)
        assert a.json() == {"input_tokens": 7}, a.text
        o = client.post(OPENAI_COUNT, json=COUNT_RESP, headers=AUTH)
        assert o.json() == {
            "object": "response.input_tokens",
            "input_tokens": 11,
        }, o.text
        assert a.headers["cache-control"] == o.headers["cache-control"] == "no-store"
        blocked = client.post(OPENAI_COUNT, json=COUNT_RESP, headers=AUTH)
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "token_rate_limit"
    async with db.AsyncSession(storage) as s:
        token = await s.get(db.ApiToken, db.digest("air_test"))
        assert token.activity["requests"] == 2
        assert not token.activity.get("pending")
        assert not token.activity.get("day", {}).get("tokens")
        assert not (await s.exec(select(CostCall))).all()
        assert not (await s.exec(select(CostPeriod))).all()


async def test_counts_reject_generation_fields_and_other_origins(storage):
    await setup_native(storage)
    with TestClient(
        make(storage, lambda _: pytest.fail("unexpected upstream request"))
    ) as c:
        for path, body in [
            (ANTHROPIC_COUNT, MSG),
            (OPENAI_COUNT, RESP),
            (OPENAI_COUNT, {**COUNT_RESP, "stream": True}),
            (ANTHROPIC_COUNT, {**COUNT_MSG, "model": "a/m"}),
            (OPENAI_COUNT, {**COUNT_RESP, "model": "b/m"}),
            (OPENAI_COUNT, {**COUNT_RESP, "previous_response_id": "private"}),
        ]:
            rejection = c.post(path, json=body, headers=AUTH)
            assert rejection.status_code == 400
            if body in (MSG, RESP):
                assert (
                    "Omit output token limits" in rejection.json()["error"]["message"]
                )
        assert (
            c.post(ANTHROPIC_COUNT, json=COUNT_MSG, headers={**AUTH, **KEY}).status_code
            == 401
        )


async def test_count_failures_redact_provider_data(storage):
    await setup_native(storage)
    results = iter(
        [
            httpx.Response(200, json={"input_tokens": True, "message": "private"}),
            httpx.Response(200, json={"input_tokens": -1, "message": "private"}),
            httpx.Response(200, json={"object": "response", "input_tokens": 2}),
            httpx.Response(
                429,
                json={"error": {"message": "private"}},
                headers={"retry-after": "5"},
            ),
        ]
    )

    def send(request):
        if request.method == "GET":
            return upstream(request)
        assert request.url.path == OPENAI_COUNT
        return next(results)

    with TestClient(make(storage, send)) as c:
        for status in (502, 502, 502, 429):
            resp = c.post(OPENAI_COUNT, json=COUNT_RESP, headers=AUTH)
            assert resp.status_code == status
            assert "private" not in resp.text
        assert resp.headers["retry-after"] == "5"


async def test_counts_require_direct_access(storage):
    await setup_native(storage, Policy(aliases=["test"]))
    with TestClient(
        make(storage, lambda _: pytest.fail("unexpected upstream request"))
    ) as c:
        for path, payload in ((OPENAI_COUNT, COUNT_RESP), (ANTHROPIC_COUNT, COUNT_MSG)):
            response = c.post(path, json=payload, headers=AUTH)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "alias_required"


async def test_counts_preserve_pending_generation_and_tool_schemas(storage):
    import time

    await setup_native(storage, Policy(budget=100))
    pending = time.time()
    async with db.AsyncSession(storage) as s, s.begin():
        token = await s.get(db.ApiToken, db.digest("air_test"))
        token.activity = {"pending": pending}
    schema = {"type": "object", "properties": {"place": {"type": "string"}}}
    payloads = {
        ANTHROPIC_COUNT: {
            **COUNT_MSG,
            "system": "test",
            "tools": [{"name": "lookup", "input_schema": schema}],
        },
        OPENAI_COUNT: {
            **COUNT_RESP,
            "instructions": "test",
            "tools": [{"type": "function", "name": "lookup", "parameters": schema}],
        },
    }

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert json.loads(req.content) == {**payloads[req.url.path], "model": "m"}
        result = {"input_tokens": 32, "private": "redacted"}
        if req.url.path == OPENAI_COUNT:
            result["object"] = "response.input_tokens"
        return httpx.Response(200, json=result)

    with TestClient(make(storage, send)) as c:
        for path, payload in payloads.items():
            resp = c.post(path, json=payload, headers=AUTH)
            assert resp.json()["input_tokens"] == 32
            assert "redacted" not in resp.text
    async with db.AsyncSession(storage) as s:
        token = await s.get(db.ApiToken, db.digest("air_test"))
        assert token.activity["pending"] == pending


async def test_model_detail_native_endpoints(storage):
    await setup_native(storage)
    with TestClient(make(storage, upstream), headers=AUTH) as client:
        chat = [
            "/v1/chat/completions",
            "/v1/chat/completions/validate",
            "/v1/responses/compact",
        ]
        alias = client.get("/v1/models/test").json()
        assert alias["supported_endpoints"] == chat + [OPENAI]
        for model, endpoints in [
            ("a/m", [OPENAI, OPENAI_COUNT]),
            ("b/m", [CLAUDE, ANTHROPIC_COUNT, OPENAI]),
        ]:
            item = client.get("/v1/models/" + model).json()
            assert item.keys() == alias.keys()
            assert item["supported_endpoints"] == chat + endpoints
            assert item["top_provider"]["max_completion_tokens"] == 4096
            assert item["pricing"]
            assert "pricing" not in item["capabilities"][0]
