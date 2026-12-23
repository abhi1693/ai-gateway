"""Advanced Responses controls across native and translated requests."""

import json

import httpx
import job_store
import pytest
from protocols.completion import FunctionCalls
from protocols.registry import parse
from service import Router
from test_alias_execution import AUTH
from test_aliases import A, B
from test_native_api import OPENAI, RESP, output, setup_native, upstream
from test_routing import update_alias

LOOKUP = {"type": "function", "name": "lookup"}
TOOLS = [LOOKUP, {"type": "function", "name": "other"}]
CHOICE = {"type": "allowed_tools", "mode": "required", "tools": [LOOKUP]}
SCHEMA = {
    "type": "object",
    "properties": {"value": {"type": "string"}},
    "required": ["value"],
    "additionalProperties": False,
}
FORMAT = {"type": "json_schema", "name": "answer", "strict": True, "schema": SCHEMA}


def test_tool_subset():
    body = {**RESP, "tools": TOOLS, "tool_choice": CHOICE}
    native, view = parse(body, "responses", None)
    assert native.outbound("m", 128)["tool_choice"] == CHOICE
    assert native.body["tools"] == TOOLS
    assert view["tools"] == [{"type": "function", "function": {"name": "lookup"}}]
    assert view["tool_choice"] == "required"
    with pytest.raises(ValueError):
        FunctionCalls(body).add(
            {
                "type": "function",
                "id": "call",
                "function": {"name": "other", "arguments": "{}"},
            }
        )


@pytest.mark.parametrize(
    "override",
    [
        {"tools": []},
        {"mode": "none"},
        {"tools": [LOOKUP, LOOKUP]},
        {"tools": [{"type": "function", "name": "unknown"}]},
    ],
)
def test_invalid_subset(override):
    with pytest.raises(ValueError):
        parse(
            {**RESP, "tools": TOOLS, "tool_choice": {**CHOICE, **override}},
            "responses",
            None,
        )


async def test_background_alias_controls(storage):
    await setup_native(storage)
    await update_alias(storage, strategy="failover", targets=[B, A])
    sent = []

    def send(req):
        if req.method == "GET":
            if req.url.host != "api.anthropic.com":
                return upstream(req)
            capabilities = {
                "thinking": {"types": {"disabled": {"supported": True}}},
                "structured_outputs": {"supported": True},
            }
            return httpx.Response(
                200, json={"data": [{"id": "m", "capabilities": capabilities}]}
            )
        sent.append(json.loads(req.content))
        result = output(True)
        result["content"][0]["text"] = '{"value":"ok"}'
        return httpx.Response(200, json=result)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        body = {
            **RESP,
            "background": True,
            "model": "test",
            "reasoning": {"effort": "none"},
        }
        for bad in ({"strict": "false"}, {"name": "bad name"}, {"schema": []}):
            error = await c.post(
                OPENAI, json={**body, "text": {"format": {**FORMAT, **bad}}}
            )
            assert (
                error.status_code == 400
                and error.json()["error"]["code"] == "invalid_response_format"
            )
        assert await job_store.claim(storage) is None
        queued = await c.post(OPENAI, json={**body, "text": {"format": FORMAT}})
        assert queued.status_code == 200, queued.text
        state = await router.jobs.execute(await job_store.claim(storage))
        result = (await c.get(queued.headers["location"])).json()
        assert state == "succeeded", result
        assert sent[0]["thinking"] == {"type": "disabled"}
        assert sent[0]["output_config"] == {
            "format": {"type": "json_schema", "schema": SCHEMA}
        }
        assert (
            result["text"]["format"] == FORMAT
            and result["reasoning"] == body["reasoning"]
        )
