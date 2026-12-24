import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_alias_execution import AUTH, make
from test_embedding_providers import configure
from test_routing import update_alias

PATH = "/v1/rerank"


@pytest.mark.parametrize(
    "service,model",
    [
        ("together", "mixedbread-ai/mxbai-rerank-large-v2"),
        ("fireworks", "accounts/fireworks/models/qwen3-reranker-8b"),
        ("openrouter", "vendor/ranker"),
        ("vllm", "rank"),
        ("custom", "score"),
    ],
)
async def test_rerank(storage, service, model):
    base = await configure(storage, service)
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": model} for n in ("a", "b")],
    )
    target = "a/" + model
    docs = ["private first", "second"]

    def send(req):
        if req.method == "GET":
            if req.url.path == "/openapi.json":
                return httpx.Response(200, json={"paths": {PATH: {"post": {}}}})
            assert str(req.url) == base + (
                "/rerank/models" if service == "openrouter" else "/models"
            )
            row = {"id": model}
            if service == "custom":
                row["supported_endpoints"] = [PATH]
            rows = [row]
            if service not in ("vllm", "openrouter"):
                rows.append({"id": "chat"})
            return httpx.Response(
                200,
                json=rows if service in ("together", "fireworks") else {"data": rows},
            )
        assert str(req.url) == base + "/rerank"
        body = json.loads(req.content)
        assert body == {
            "model": model,
            "query": "which",
            "documents": docs,
            "top_n": body["top_n"],
        }
        rows = [
            {"index": 0, "relevance_score": 0.1, "document": "fake"},
            {"index": 1, "relevance_score": 0.9, "secret": "extra"},
        ]
        return httpx.Response(
            200,
            json={
                ("data" if service == "fireworks" else "results"): rows,
                "usage": {"prompt_tokens": 7, "total_tokens": 7},
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as c:
        detail = c.get("/v1/models/" + target + "?purpose=rerank")
        assert detail.status_code == 200, detail.text
        assert detail.json()["supported_endpoints"] == [PATH]
        assert {r["id"] for r in c.get("/v1/models?purpose=rerank").json()["data"]} == {
            target,
            "test",
        }
        body = {"model": target, "query": "which", "documents": docs}
        result = c.post(PATH, json=body)
        assert result.status_code == 200, result.text
        assert result.json()["results"] == [
            {"index": 1, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.1},
        ]
        trace = c.get("/v1/traces/" + result.headers["x-ai-trace-id"])
        assert trace.json()["outcome"] == "completed"
        assert "private first" not in trace.text
        result = c.post(
            PATH, json={**body, "model": "test", "top_n": 1, "return_documents": True}
        )
        assert result.status_code == 200, result.text
        assert result.json()["model"] == "test"
        assert result.json()["results"] == [
            {"index": 1, "relevance_score": 0.9, "document": {"text": "second"}}
        ]
        assert c.post(PATH, json={**body, "model": "a/chat"}).status_code == 404
        for invalid in (
            {"top_n": 0},
            {"top_n": 3},
            {"top_n": True},
            {"documents": []},
            {"documents": [""]},
            {"return_documents": "true"},
            {"query": " "},
            {"stream": True},
        ):
            assert c.post(PATH, json={**body, **invalid}).status_code == 400


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"index": 0, "relevance_score": 0.5}] * 2,
        [{"index": -1, "relevance_score": 0.5}],
        [{"index": 2, "relevance_score": 0.5}],
        [{"index": True, "relevance_score": 0.5}],
        [{"index": 1, "relevance_score": float("nan")}],
        [{"index": 1, "relevance_score": "high"}],
        [{"index": 1, "relevance_score": True}],
    ],
)
def test_invalid_rankings(rows):
    from protocols.rerank import normalize

    with pytest.raises(ValueError):
        normalize({"results": rows}, {"documents": ["a", "b"], "top_n": 1}, None)
