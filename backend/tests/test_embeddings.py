import json

import httpx
import pytest
from costs.models import CostCall
from fastapi.testclient import TestClient
from sqlmodel import select
from storage import database as db
from test_alias_execution import AUTH, Policy, make, seed

PATH = "/v1/embeddings"


def provider(calls):
    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "m", "type": "embedding"}, {"id": "n"}]}
            )
        assert req.url.path == PATH
        data = json.loads(req.content)
        calls.append(data)
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "m",
                "usage": {"prompt_tokens": 2, "total_tokens": 2},
                "data": [
                    {"object": "embedding", "index": 0, "embedding": [0.25, -0.5]}
                ],
            },
        )

    return send


@pytest.mark.parametrize("target", ["a/m", "test"])
async def test_embeddings(storage, target):
    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as c:
        r = c.post(PATH, json={"model": target, "input": "hi", "dimensions": 2})
        assert r.status_code == 200, r.text
        assert r.json()["model"] == target
        assert calls == [{"model": "m", "input": "hi", "dimensions": 2}]
        assert {
            row["id"] for row in c.get("/v1/models?purpose=embedding").json()["data"]
        } == {"a/m", "b/m", "test"}
        assert "a/m" not in {row["id"] for row in c.get("/v1/models").json()["data"]}
        detail = c.get("/v1/models/" + target + "?purpose=embedding").json()
        assert detail["supported_endpoints"] == [PATH]
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert row.operation == "embedding"
        assert float(row.usd) == 0.000002


@pytest.mark.parametrize(
    "payload",
    [
        {"input": ""},
        {"input": []},
        {"input": [True]},
        {"input": [1, "two"]},
        {"input": [[]]},
        {"input": [-1]},
        {"input": "hi", "dimensions": False},
        {"input": "hi", "encoding_format": "binary"},
        {"input": "hi", "stream": True},
        {"input": ["hi", ""]},
    ],
)
def test_invalid_input(payload):
    from protocols.embeddings import parse

    with pytest.raises(ValueError):
        parse(json.dumps({"model": "a/m", **payload}))


async def test_restricted_and_wrong_operation(storage):
    await seed(storage, Policy(aliases=["test"]))
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        assert (
            client.post(PATH, json={"model": "a/m", "input": "hi"}).status_code == 403
        )
        assert [
            r["id"] for r in client.get("/v1/models?purpose=embedding").json()["data"]
        ] == ["test"]
        assert (
            client.post(
                PATH, json={"model": "test", "input": "hi", "stream": True}
            ).status_code
            == 400
        )
        assert (
            client.post(
                PATH,
                json={"model": "test", "input": "hi"},
                headers={"Authorization": "Bearer invalid"},
            ).status_code
            == 401
        )
    assert not calls


async def test_budget_and_operation_filter(storage):
    from test_costs import budget

    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(budget("0.000002"))
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        assert (
            client.post(PATH, json={"model": "a/n", "input": "hi"}).status_code == 404
        )
        assert (
            client.post(
                "/v1/chat/completions",
                json={"model": "a/m", "messages": [{"role": "user", "content": "hi"}]},
            ).status_code
            == 404
        )
        assert (
            client.post(PATH, json={"model": "a/m", "input": "hello"}).status_code
            == 429
        )
        result = client.post(PATH, json={"model": "a/m", "input": [100, 200]})
        assert result.status_code == 200, result.text
        assert (
            client.post(PATH, json={"model": "a/m", "input": "hi"}).status_code == 429
        )
    assert len(calls) == 1


async def test_failover(storage):
    await seed(storage, Policy())
    posts = []

    def send(req):
        if req.method == "POST":
            posts.append(req.url.host)
            if len(posts) == 1:
                return httpx.Response(429, json={"error": {"message": "slow down"}})
        return provider([])(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        result = client.post(PATH, json={"model": "test", "input": "hi"})
        assert result.status_code == 200, result.text
        assert result.json()["model"] == "test"
    assert posts == ["a.example", "b.example"]


async def test_sdk_batch(storage):
    import base64
    import struct

    from openai import OpenAI

    await seed(storage, Policy())

    def send(req):
        if req.method == "GET":
            return provider([])(req)
        data = json.loads(req.content)
        assert data["model"] == "m"
        assert data["dimensions"] == 2
        assert data["encoding_format"] == "base64"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "m",
                "usage": {"prompt_tokens": 3, "total_tokens": 3},
                "data": [
                    {
                        "object": "embedding",
                        "index": i,
                        "embedding": base64.b64encode(
                            struct.pack("<ff", i, 1)
                        ).decode(),
                    }
                    for i in (1, 0)
                ],
            },
        )

    with TestClient(make(storage, send)) as client:
        sdk = OpenAI(
            api_key="air_test",
            base_url="http://testserver/v1",
            http_client=client,
            max_retries=0,
        )
        for inputs in (["hi", "there"], [[1, 2], [3]]):
            result = sdk.embeddings.create(input=inputs, model="a/m", dimensions=2)
            assert [v.embedding for v in result.data] == [[0, 1], [1, 1]]
            assert result.usage.total_tokens == 3


@pytest.mark.parametrize("vector", [[float("nan")], [True], [], [0.1], "invalid"])
def test_malformed_output(vector):
    from protocols.embeddings import validate

    with pytest.raises(ValueError):
        validate(
            {
                "object": "list",
                "data": [{"object": "embedding", "index": 0, "embedding": vector}],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
            {"input": "hi", "dimensions": 2},
            "test",
        )


@pytest.mark.parametrize("indices", [[0, 0], [0, 2], [0, True]])
def test_embedding_indices_must_be_unique_in_range_integers(indices):
    from protocols.embeddings import validate

    body = {
        "object": "list",
        "data": [
            {"object": "embedding", "index": index, "embedding": [0.25]}
            for index in indices
        ],
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }
    with pytest.raises(ValueError):
        validate(body, {"input": ["first", "second"]}, "test")


@pytest.mark.parametrize(
    "service,model",
    [
        ("openai", "text-embedding-3-small"),
        ("openrouter", "openai/text-embedding-3-small"),
    ],
)
async def test_official_catalog_and_delivery(storage, service, model):
    from config.settings import OPENAI_BASE, OPENROUTER_BASE

    await seed(storage, Policy(connections=["provider/a"]))
    base = OPENAI_BASE if service == "openai" else OPENROUTER_BASE
    async with db.AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.config = {
            **row.config,
            "providers": {
                **row.config["providers"],
                "a": {"base_url": base, "provider_id": service},
            },
        }
    requests = []

    def send(req):
        requests.append(str(req.url))
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": model}]})
        assert json.loads(req.content) == {"model": model, "input": "hi"}
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": model,
                "data": [{"object": "embedding", "index": 0, "embedding": [0.25]}],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        name = "a/" + model
        result = client.get("/v1/models/" + name + "?purpose=embedding")
        assert result.status_code == 200, result.text
        assert result.json()["architecture"]["output_modalities"] == ["embedding"]
        if service == "openai":
            assert result.json()["capabilities"][0]["dimensions"] == 1536
            assert (
                client.post(
                    PATH, json={"model": name, "input": "hi", "dimensions": 1537}
                ).status_code
                == 400
            )
        response = client.post(PATH, json={"model": name, "input": "hi"})
        assert response.status_code == 200, response.text
        assert response.json()["model"] == name
    assert requests == [
        base + ("/models" if service == "openai" else "/embeddings/models"),
        base + "/embeddings",
    ]


async def test_nested_embedding_alias(storage):
    from test_aliases import INTERNAL, ROOT, setup

    await setup(
        storage,
        {"test": ROOT, "workers": INTERNAL},
        Policy(aliases=["test"], connections=["provider/b"]),
    )
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        result = client.post(PATH, json={"model": "test", "input": [1, 2]})
        assert result.status_code == 200, result.text
        assert result.json()["model"] == "test"
        assert (
            client.post(PATH, json={"model": "workers", "input": "hi"}).status_code
            == 403
        )
    assert calls == [{"model": "m", "input": [1, 2]}]


async def test_invalid_provider_response_is_redacted(storage):
    await seed(storage, Policy())

    def send(req):
        if req.method == "GET":
            return provider([])(req)
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"object": "embedding", "index": 0, "embedding": "private value"}
                ],
                "usage": {"prompt_tokens": 2, "total_tokens": 2},
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        r = client.post(PATH, json={"model": "a/m", "input": "hi"})
        assert r.status_code == 502
        assert "private value" not in r.text
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert float(row.usd) == 0.000002
