import json

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from storage.response_store import expand_input
from test_alias_execution import AUTH, make
from test_aliases import A, B
from test_native_api import OPENAI, output, setup_native, upstream
from test_routing import update_alias


@pytest.mark.parametrize("thread", [True, False])
async def test_refusal_through_alias(storage, thread):
    await setup_native(storage)
    await update_alias(storage, strategy="failover", targets=[B, A])
    sent = []
    refusal = {"type": "refusal", "refusal": "Cannot help"}

    def send(req):
        if req.method == "GET":
            return upstream(req)
        sent.append(json.loads(req.content))
        if len(sent) == 1:
            result = output(False)
            result["output"][0]["content"] = [{**refusal, "private": "secret"}]
            return httpx.Response(200, json=result)
        return httpx.Response(200, json=output(True))

    with TestClient(make(storage, send), headers=AUTH) as client:
        follow = {}
        if thread:
            key = client.post("/v1/conversations", json={}).json()["id"]
            follow["conversation"] = key
        first = client.post(
            OPENAI, json={"model": "a/m", "input": "hi", "store": True, **follow}
        )
        assert first.status_code == 200, first.text
        if thread:
            items = client.get(f"/v1/conversations/{key}/items?order=asc").json()[
                "data"
            ]
            assert items[1]["content"] == [refusal]
        else:
            follow["previous_response_id"] = first.json()["id"]
        reply = client.post(OPENAI, json={"model": "test", "input": "why", **follow})
        assert reply.status_code == 200, reply.text
        assert sent[1]["messages"][1] == {
            "role": "assistant",
            "content": [{"type": "text", "text": "Cannot help"}],
        }
        assert "secret" not in json.dumps(sent[1])


def test_replay_fields():
    image = {
        "type": "input_image",
        "image_url": "data:image/png;base64,AAAA",
        "detail": "low",
    }
    text = {"type": "input_text", "text": "hi"}
    inputs = [
        {
            "type": "message",
            "role": "user",
            "content": [
                {**text, "logprobs": ["private"], "annotations": ["private"]},
                image,
            ],
        }
    ]
    body = {"input": "next"}
    expand_input(body, [output(False), inputs], require_input=True)
    assert body["input"][0]["content"] == [text, image]
    assert "private" in json.dumps(inputs)


async def test_parallel_results(storage):
    await setup_native(storage)
    sent = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as client:
        calls = [
            {"type": "function_call", "name": "find", "arguments": "{}", "call_id": i}
            for i in ("a", "b")
        ]
        key = client.post("/v1/conversations", json={"items": calls}).json()["id"]

        def run(ids):
            results = [
                {"type": "function_call_output", "output": "ok", "call_id": i}
                for i in ids
            ]
            return client.post(
                OPENAI, json={"model": "a/m", "input": results, "conversation": key}
            )

        for ids in ("a", "aa", "ac", "abb"):
            reply = run(ids)
            assert reply.status_code == 400, reply.text
            assert reply.json()["error"]["code"] == "invalid_tool_history"
        assert not sent
        reply = run("ba")
        assert reply.status_code == 200, reply.text
        assert [i["call_id"] for i in sent[0]["input"]] == list("abba")


@pytest.mark.parametrize("saved", [None, [], [{}, None], ["invalid", []]])
def test_malformed_stored_history_is_unavailable(saved):
    with pytest.raises(HTTPException) as exc:
        expand_input({"input": "continue"}, saved, require_input=True)
    assert exc.value.status_code == 503
    assert exc.value.detail == "response_unavailable"
