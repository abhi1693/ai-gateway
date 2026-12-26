"""Exercise search without sending prompts to external services."""

import json
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference import searxng
from inference.service import Router
from storage import database as db
from storage import job_store
from test_alias_execution import CHAT, DIRECT, PREVIEW, make, provider
from test_routing import AUTH, DATA, seed, update_alias

OPTIONS = {"provider": "searxng"}


def test_search_results_drop_embedded_credentials():
    safe = {"title": "Safe", "url": "https://example.org/safe", "content": "result"}
    rows = searxng.context(
        {
            "results": [
                {
                    "title": "Private",
                    "url": "https://:secret@example.org/private",
                    "content": "do not include",
                },
                safe,
            ]
        }
    )
    assert rows == [{"title": "Safe", "url": safe["url"], "snippet": "result"}]


async def test_search_configuration(storage, monkeypatch):
    await seed(storage, Policy())
    calls = []
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    payload = {**DIRECT, "web_search_options": OPTIONS}
    with TestClient(make(storage, provider(calls)), headers=AUTH) as c:

        def capabilities():
            return c.options(CHAT, params={"model": "a/m"}).json()["variants"][0]

        assert "search_providers" not in capabilities()
        for path in (CHAT, PREVIEW, "/v1/jobs"):
            res = c.post(path, json=payload, headers={"X-Playground-Search": "true"})
            assert res.status_code == 403
            assert "search_provider_disabled" in res.text
        monkeypatch.setenv("API_SEARCH_PROVIDER", "searxng")
        res = c.post(CHAT, json={**payload, "web_search_options": {}})
        assert res.status_code == 400
        assert "searxng_unconfigured" in res.text
        monkeypatch.setenv("SEARXNG_URL", "http://search:8080")
        assert "searxng" in capabilities()["search_providers"]
        for bad in (
            {"provider": "external"},
            {**OPTIONS, "url": "https://other.test"},
            {**OPTIONS, "query": " "},
            {**OPTIONS, "query": "x" * 513},
        ):
            assert (
                c.post(CHAT, json={**DIRECT, "web_search_options": bad}).status_code
                == 400
            )
        assert not calls


async def test_search_routing(storage, monkeypatch):
    await seed(storage, Policy())
    monkeypatch.setenv("SEARXNG_URL", "http://search:8080")
    monkeypatch.setenv("API_SEARCH_PROVIDER", "searxng")
    queries = []
    calls = []

    async def search(q):
        queries.append(q)
        return searxng.context(
            {
                "results": [
                    {
                        "title": "Result",
                        "url": "https://example.org",
                        "content": "found",
                    }
                ]
            }
        )

    monkeypatch.setattr(searxng, "search", search)
    messages = [
        {"role": "system", "content": "secret"},
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "new question"},
    ]
    payload = {**DIRECT, "messages": messages, "web_search_options": {}}
    with TestClient(make(storage, provider(calls)), headers=AUTH) as c:
        assert c.post(PREVIEW, json=payload).json()["valid"]
        assert not calls
        assert not queries
        result = c.post(CHAT, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["web_search_calls"] == 1
        assert result.json()["web_search_provider"] == "searxng"
        assert calls[-1]["messages"][:-1] == messages[:-1]
        assert "https://example.org" in calls[-1]["messages"][-1]["content"]
        assert "web_search_options" not in calls[-1]
        details = result.json()["web_search_details"]
        assert details["query"] == "new question"
        assert details["duration_ms"] >= 0
        assert details["sources"][0]["url"] == "https://example.org"
        assert queries == ["new question"]
        await update_alias(
            storage,
            web_search="enable",
            search_provider="searxng",
            require_search=True,
            require_search_query=True,
        )
        res = c.post(CHAT, json=DATA)
        assert res.status_code == 400
        assert "search_query_required" in res.text
        res = c.post(
            CHAT, json={**DATA, "web_search_options": {**OPTIONS, "query": "custom"}}
        )
        assert res.status_code == 200, res.text
        assert res.json()["web_search_provider"] == "searxng"
        assert queries == ["new question", "custom"]
        assert "web_search_options" not in calls[-1]
        await update_alias(storage, web_search="deny", require_search=False)
        assert (
            c.post(CHAT, json={**DATA, "web_search_options": OPTIONS}).status_code
            == 403
        )
        assert len(queries) == len(calls) == 2


async def test_search_http(monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "https://search.test/prefix/")

    def send(req):
        assert req.url == httpx.URL("https://search.test/prefix/search")
        assert "authorization" not in req.headers
        assert "cookie" not in req.headers
        assert parse_qs(req.content.decode()) == {
            "q": ["example"],
            "format": ["json"],
            "categories": ["general"],
        }
        row = {"url": "https://example.org", "title": "Test", "content": "a" * 900}
        return httpx.Response(
            200,
            json={"results": [row, row, {"url": "javascript:bad", "title": "skip"}]},
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(send), **kw),
    )
    suffix = searxng.prompt(await searxng.search("example"))
    assert suffix.count("https://example.org") == 1
    assert "javascript" not in suffix
    assert len(json.dumps(suffix).encode()) <= searxng.RESERVE
    with pytest.raises(searxng.SearchError):
        searxng.context({"results": []})
    assert (
        searxng.query(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "new"},
                        {"type": "file", "file": {"filename": "private"}},
                    ],
                }
            ]
        )
        == "new"
    )


async def test_stream_and_search_failure(storage, monkeypatch):
    await seed(storage, Policy())
    monkeypatch.setenv("SEARXNG_URL", "http://search:8080")
    monkeypatch.setenv("API_SEARCH_PROVIDER", "searxng")
    sent = []

    async def search(q):
        if q == "failed":
            raise searxng.SearchError("searxng_unavailable")
        return [
            {
                "title": "Result",
                "url": "https://example.org",
                "snippet": "retrieved data",
            }
        ]

    def send(req):
        if req.method == "GET":
            return provider([])(req)
        sent.append(json.loads(req.content))
        chunk = {
            "choices": [
                {"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}
            ]
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n",
        )

    monkeypatch.setattr(searxng, "search", search)
    with TestClient(make(storage, send), headers=AUTH) as c:
        result = c.post(
            CHAT, json={**DIRECT, "web_search_options": {**OPTIONS, "query": "failed"}}
        )
        assert result.status_code == 502
        assert not sent
        result = c.post(
            CHAT, json={**DIRECT, "web_search_options": OPTIONS, "stream": True}
        )
        assert result.status_code == 200, result.text
        assert "web_search_provider" in result.text, result.text
        assert "retrieved data" in sent[-1]["messages"][-1]["content"]
        assert "web_search_details" in result.text
        assert "web_search_options" not in sent[-1]


async def test_search_provider_policy(storage, monkeypatch):
    await seed(storage, Policy())
    calls = []
    queries = []
    monkeypatch.setenv("SEARXNG_URL", "http://search:8080")
    monkeypatch.setenv("API_SEARCH_PROVIDER", "provider")

    async def search(q):
        queries.append(q)
        return [{"title": "Result", "url": "https://example.org", "snippet": "Example"}]

    monkeypatch.setattr(searxng, "search", search)
    router = Router(storage, transport=httpx.MockTransport(provider(calls)))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as client:
        for base in (DIRECT, DATA):
            for path in (CHAT, PREVIEW, "/v1/jobs"):
                response = await client.post(
                    path, json={**base, "web_search_options": OPTIONS}
                )
                if path == PREVIEW and base is DATA:
                    assert response.json()["valid"] is False
                else:
                    assert response.status_code == 403
                assert "search_provider_disabled" in response.text
        assert not queries
        assert not calls
        await update_alias(storage, strategy="balanced", search_provider="searxng")
        request = {**DATA, "web_search_options": {}}
        response = await client.post("/v1/jobs", json=request)
        assert response.status_code == 202, response.text
        assert (
            await router.jobs.execute(await job_store.claim(storage, batch=False))
            == "succeeded"
        )
        assert queries == ["hi"]
        assert "web_search_options" not in calls[-1]
        async with db.AsyncSession(storage) as session, session.begin():
            row = await session.get(db.Workspace, "local")
            row.config = {
                **row.config,
                "aliases": {
                    **row.config["aliases"],
                    "outer": {"strategy": "balanced", "targets": [{"alias": "test"}]},
                },
            }
            row.revision += 1
        result = await client.post(CHAT, json={**request, "model": "outer"})
        assert result.status_code == 200, result.text
        assert result.json()["web_search_provider"] == "searxng"
        assert queries == ["hi", "hi"]
        monkeypatch.setenv("API_SEARCH_PROVIDER", "searxng")
        await update_alias(storage, search_provider="provider")
        response = await client.post(CHAT, json={**DATA, "web_search_options": OPTIONS})
        assert response.status_code == 403
        assert len(calls) == len(queries) == 2
        monkeypatch.setenv("API_SEARCH_PROVIDER", "unknown")
        assert (
            await client.post(CHAT, json={**DIRECT, "web_search_options": {}})
        ).status_code == 503
        assert (await client.post(CHAT, json=DIRECT)).status_code == 200


async def test_failover_reuses_search_only_within_request(storage, monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://search:8080")
    monkeypatch.setenv("API_SEARCH_PROVIDER", "searxng")
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        web_search="enable",
        require_search=True,
        max_searches=1,
        max_web_operations=1,
        targets=[{"connection": n, "model": "m"} for n in ("a", "b")],
    )
    queries, calls = [], []

    async def search(q):
        queries.append(q)
        return [
            {
                "title": "Result",
                "url": "https://example.org",
                "snippet": "fresh-" + str(len(queries)),
            }
        ]

    monkeypatch.setattr(searxng, "search", search)
    errors = [httpx.Response(503), "ok", httpx.Response(503), "ok"]
    with TestClient(make(storage, provider(calls, *errors)), headers=AUTH) as c:
        for i in (1, 2):
            result = c.post(CHAT, json=DATA, headers={"X-AI-Trace": "true"})
            assert result.is_success, result.text
            answer = result.json()
            assert answer["web_search_calls"] == 1
            assert answer["web_search_provider"] == "searxng"
            assert queries == ["hi"] * i
            assert calls[-2] == calls[-1]
            assert "web_search_options" not in calls[-1]
            assert "fresh-" + str(i) in calls[-1]["messages"][-1]["content"]
            assert "fresh-" not in json.dumps(answer["routing"])
            assert [item["searches"] for item in answer["routing"]["attempts"]] == [
                1,
                0,
            ]


@pytest.mark.parametrize(
    "address", ["https://example.org:0", "https://[invalid", "https://search.test:bad"]
)
def test_malformed_search_endpoint_is_unconfigured(monkeypatch, address):
    monkeypatch.setenv("SEARXNG_URL", address)
    assert searxng.endpoint() is None


async def test_search_rejects_missing_configuration_and_non_user_turns(monkeypatch):
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    with pytest.raises(searxng.SearchError, match="searxng_unconfigured"):
        await searxng.search("test")
    monkeypatch.setenv("SEARXNG_URL", "https://search.test")
    query = searxng.query(
        [
            {"role": "user", "content": "private"},
            {"role": "assistant", "content": "answer"},
        ]
    )
    assert query == ""
    with pytest.raises(searxng.SearchError, match="search_query_required"):
        await searxng.search(query)


def test_search_uses_at_most_five_distinct_well_formed_citations():
    valid = [{"url": f"https://example.org/{i}", "title": str(i)} for i in range(6)]
    invalid = [
        "not a result",
        {"url": "https://[invalid", "title": "skip"},
        {"url": "https://example.org:bad", "title": "bad port"},
        {"url": "https://example.org/big", "title": "long", "content": "字" * 500},
    ]
    rows = searxng.context({"results": [*invalid, valid[0], *valid]})
    assert [row["title"] for row in rows] == ["0", "1", "2", "3", "4"]
    assert len(searxng.prompt(rows).encode()) < searxng.RESERVE


@pytest.mark.parametrize("payload", [None, {"results": {}}, []])
def test_invalid_search_payload_is_not_a_successful_empty_search(payload):
    with pytest.raises(searxng.SearchError, match="searxng_unavailable"):
        searxng.context(payload)


@pytest.mark.parametrize("mode", ["http", "timeout", "invalid_json", "oversize"])
async def test_search_transport_failures_return_one_public_error(monkeypatch, mode):
    monkeypatch.setenv("SEARXNG_URL", "https://search.test")

    def send(request):
        if mode == "timeout":
            raise httpx.ReadTimeout("unavailable", request=request)
        if mode == "http":
            return httpx.Response(503)
        if mode == "oversize":
            return httpx.Response(200, content=b" " * (1024 * 1024 + 1))
        return httpx.Response(200, content=b"not json")

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(send), **kw),
    )
    with pytest.raises(searxng.SearchError, match="searxng_unavailable"):
        await searxng.search("example")
