"""OpenAI hosted search uses Responses only when requested."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference import openai_search
from storage import database as db
from test_alias_execution import AUTH, CHAT, DIRECT, PREVIEW, make, provider
from test_routing import seed, update_alias


@pytest.mark.parametrize("stream", [False, True])
async def test_openai_hosted_search(storage, monkeypatch, stream):
    monkeypatch.setenv("SEARXNG_URL", "http://search:8080")
    monkeypatch.setenv("API_SEARCH_PROVIDER", "provider")
    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.config = {
            **row.config,
            "providers": {
                **row.config["providers"],
                "a": {"provider_id": "openai", "base_url": "https://api.openai.com/v1"},
            },
        }
    model = "gpt-6.3-astra"
    payload = {**DIRECT, "model": "a/" + model}
    calls = []
    retrieved = True

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": model},
                        {"id": "legacy"},
                        {"id": "gpt-5-search-api"},
                    ]
                },
            )
        calls.append(req.url.path)
        if req.url.path == CHAT:
            chat = json.loads(req.content)
            assert chat["max_completion_tokens"] > 0
            assert "max_tokens" not in chat
            return provider([])(req)
        assert req.url.path == "/v1/responses"
        body = json.loads(req.content)
        assert body["max_output_tokens"] > 0
        assert "max_completion_tokens" not in body
        assert "max_tokens" not in body
        assert body["tools"] == [{"type": "web_search"}]
        assert body["input"] == payload["messages"]
        assert body["store"] is False
        assert "web_search_options" not in body
        search = {
            "type": "web_search_call",
            "id": "ws_1",
            "status": "completed",
            "action": {"type": "search", "queries": ["sample query"]},
        }
        text = {
            "type": "output_text",
            "text": "Example",
            "annotations": (
                [
                    {
                        "type": "url_citation",
                        "url": "https://example.org",
                        "title": "Source",
                        "start_index": 0,
                        "end_index": 7,
                    }
                ]
                if retrieved
                else []
            ),
        }
        output = {"type": "message", "content": [text]}
        result = {
            "status": "completed",
            "model": model,
            "output": [search, search, output] if retrieved else [output],
            "usage": {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
        }
        if body.get("stream"):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text="data: "
                + json.dumps({"type": "response.completed", "response": result})
                + "\n\n",
            )
        return httpx.Response(200, json=result)

    with TestClient(make(storage, send), headers=AUTH) as c:
        assert c.post(CHAT, json=payload).status_code == 200
        dedicated = {**payload, "model": "a/gpt-5-search-api"}
        denied = c.post(CHAT, json=dedicated)
        assert denied.status_code == 400
        assert "web_search_required" in denied.text
        assert calls == [CHAT]
        request = {**payload, "web_search_options": {}, "stream": stream}
        assert c.post(PREVIEW, json=request).json()["valid"]
        options = c.options(CHAT, params={"model": payload["model"]}).json()
        assert all(
            "searxng" not in v.get("search_providers", []) for v in options["variants"]
        )
        override = {**request, "web_search_options": {"provider": "searxng"}}
        assert c.post(CHAT, json=override).status_code == 403
        assert c.post(CHAT, json={**request, "model": "a/legacy"}).status_code == 400
        r = c.post(CHAT, json=request)
        assert r.status_code == 200, r.text
        assert calls == [CHAT, "/v1/responses"]
        data = (
            next(
                json.loads(line[6:])
                for line in r.text.splitlines()
                if "web_search_provider" in line
            )
            if stream
            else r.json()
        )
        assert data["web_search_calls"] == 1
        assert data["web_search_provider"] == "openai"
        assert data["web_search_details"]["query"] == "sample query"
        assert (
            data["choices"][0]["delta" if stream else "message"]["annotations"][0][
                "url_citation"
            ]["url"]
            == "https://example.org"
        )
        retrieved = False
        result = c.post(CHAT, json={**request, "stream": False}).json()
        assert result["web_search_calls"] == 0
        assert "web_search_provider" not in result
        if not stream:
            await update_alias(
                storage,
                strategy="balanced",
                targets=[{"connection": "a", "model": model}],
                require_search=True,
                web_search="enable",
            )
            retrieved = True
            result = c.post(CHAT, json={**payload, "model": "test"})
            assert result.status_code == 200, result.text
            assert result.json()["web_search_provider"] == "openai"


def test_openai_pro_uses_responses_without_search():
    from config.settings import OPENAI_BASE, Provider, Settings
    from model_registry.resolve import adapter
    from providers.registry import builtin
    from test_completions import AUTH as headers
    from test_completions import gateway

    model = "gpt-5.5-pro"
    assert adapter("openai", "api", model, "chat", ["responses"])
    custom = Provider(provider_id="openai", base_url="https://proxy.example/v1")
    assert (
        builtin("openai").model(model, provider=custom).capabilities({}).protocol
        == "chat"
    )
    calls = []

    def send(req):
        assert req.headers["authorization"] == "Bearer fixture-key"
        if req.method == "GET":
            assert str(req.url) == OPENAI_BASE + "/models"
            return httpx.Response(200, json={"data": [{"id": model}]})
        assert str(req.url) == OPENAI_BASE + "/responses"
        calls.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "model": model,
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "hello"}],
                    }
                ],
                "usage": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
            },
        )

    cfg = Settings(
        providers={"work": {"base_url": OPENAI_BASE}},
        projects={"app": {"providers": ["work"]}},
    )
    app = gateway(
        cfg,
        {headers["Authorization"]: "app"},
        transport=httpx.MockTransport(send),
        keys={"work": "fixture-key"},
    )
    messages = [{"role": "user", "content": "hi"}]
    payload = {
        "model": "work/" + model,
        "messages": messages,
        "max_tokens": 128,
        "reasoning_effort": "medium",
    }
    with TestClient(app, headers=headers) as client:
        for options in ({"stream": True}, {"reasoning_effort": "low"}, {"stop": "end"}):
            assert client.post(CHAT, json={**payload, **options}).status_code == 400
        response = client.post(CHAT, json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["choices"][0]["message"]["content"] == "hello"
    assert calls == [
        {
            "model": model,
            "input": messages,
            "max_output_tokens": 128,
            "reasoning": {"effort": "medium"},
            "store": False,
        }
    ]


def test_search_annotations_across_text_parts():
    from inference.openai_search import annotate

    url = "https://example.org/article"
    note = {"type": "url_citation", "url": url, "start_index": 0, "end_index": 2}
    call = {
        "type": "web_search_call",
        "status": "completed",
        "id": "first",
        "action": {"queries": ["q" * 600, *map(str, range(12))]},
    }
    parts = [
        {"type": "output_text", "text": "A: ", "annotations": [note]},
        {"type": "refusal", "refusal": "ignored"},
        {
            "type": "output_text",
            "text": "BC",
            "annotations": [
                {**note, "start_index": False},
                {**note, "end_index": 3},
                {**note, "url": "https://user@example.org/"},
                {**note, "url": "https://["},
                {**note, "url": "file:///tmp/example"},
                {**note, "title": "Article"},
            ],
        },
    ]
    result = {"choices": [{"message": {}}]}
    annotate(
        {"output": [call, call, {"type": "message", "content": parts}]}, result, None
    )
    assert result["web_search_calls"] == 1
    details = result["web_search_details"]
    assert details["sources"] == [{"url": url, "title": "Article"}]
    assert details["query"].split(" · ") == ["q" * 512, *map(str, range(9))]
    citations = [
        a["url_citation"] for a in result["choices"][0]["message"]["annotations"]
    ]
    assert citations == [
        {"title": "example.org", "url": url, "start_index": 0, "end_index": 2},
        {"title": "Article", "url": url, "start_index": 3, "end_index": 5},
    ]


def test_search_evidence_counts_only_completed_distinct_searches():
    def call(identifier, status="completed", **action):
        return {
            "type": "web_search_call",
            "id": identifier,
            "status": status,
            "action": action,
        }

    output = [
        call("a", "in_progress", query="pending"),
        call("a", query="visible"),
        call("a", query="repeat"),
        call("b", type="open_page"),
        call("c", type="unknown", query="unsupported"),
        call("d", queries="invalid"),
        call("e", queries=[str(i) for i in range(12)]),
    ]
    result = {}
    openai_search.annotate({"output": output}, result, None)
    assert result["web_search_calls"] == 3
    assert result["web_search_details"]["query"].split(" · ") == [
        "visible",
        *map(str, range(9)),
    ]


@pytest.mark.parametrize("url", [None, "https://example.org/" + "x" * 4096])
def test_invalid_search_sources_are_omitted(url):
    note = {"type": "url_citation", "start_index": 0, "end_index": 1, "url": url}
    other = {**note, "type": "file_citation", "url": "https://example.org/"}
    part = {"type": "output_text", "text": "answer", "annotations": [other, note]}
    message = {}
    result = {"choices": [{"message": message}]}
    output = [
        {"type": "web_search_call", "status": "completed", "id": "one"},
        {"type": "message", "content": [part]},
    ]
    openai_search.annotate({"output": output}, result, None)
    assert result["web_search_details"] == {"sources": []}
    assert "annotations" not in message
