"""Public discovery, delivery and accounting through provider-specific fixtures."""

import base64
import json
import struct

import httpx
import pytest
from costs.models import CostCall
from fastapi.testclient import TestClient
from providers.registry import builtin
from sqlmodel import select
from storage import database as db
from test_alias_execution import AUTH, Policy, make, seed
from test_embeddings import PATH

CASES = [
    ("mistral", {"capabilities": {"completion_chat": False, "embedding": True}}),
    ("together", {"type": "embeddings"}),
    ("fireworks", {"kind": "EMBEDDING", "supportsChat": False}),
    ("gemini", {}),
    ("ollama", {}),
    ("lmstudio", {}),
    ("vllm", {}),
    ("custom", {"architecture": {"output_modalities": ["embedding"]}}),
]


async def configure(storage, service):
    await seed(storage, Policy(connections=["provider/a"]))
    item = builtin(service)
    base = item.url if item else "https://compatible.example/v1"
    async with db.AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        provider = {"base_url": base}
        if item:
            provider.update(provider_id=item.id, allow_private_http=item.local)
        row.config = {
            **row.config,
            "providers": {**row.config["providers"], "a": provider},
        }
    return base


@pytest.mark.parametrize("service,fields", CASES)
async def test_provider_vectors(storage, service, fields):
    base = await configure(storage, service)
    calls = []

    def send(req):
        path = req.url.path
        if str(req.url) == base + "/models":
            rows = [{"id": "m", **fields}]
            return httpx.Response(
                200,
                json=rows if service in ("together", "fireworks") else {"data": rows},
            )
        if service == "gemini" and path == "/v1beta/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/m",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                        {
                            "name": "models/secret",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ]
                },
            )
        if service == "lmstudio" and path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"key": "m", "type": "embedding"},
                        {"key": "secret", "type": "embedding"},
                    ]
                },
            )
        if service == "vllm" and path == "/openapi.json":
            return httpx.Response(200, json={"paths": {"/v1/embeddings": {"post": {}}}})
        body = json.loads(req.content)
        if service == "ollama" and path == "/api/show":
            assert body == {"model": "m"}
            return httpx.Response(200, json={"capabilities": ["embedding"]})
        calls.append(path)
        assert body["model"] == "m"
        assert body["input"] == ["hi", "hey"]
        assert (
            body.get("output_dimension" if service == "mistral" else "dimensions") == 2
        )
        vectors = [[0.5, -0.5], [0.25, 1]]
        if service == "ollama":
            assert path == "/api/embed"
            assert body["truncate"] is False
            return httpx.Response(
                200, json={"embeddings": vectors, "prompt_eval_count": 3}
            )
        assert str(req.url) == base + "/embeddings"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "m",
                "usage": {"prompt_tokens": 3, "total_tokens": 3},
                "data": [
                    {"index": i, "object": "embedding", "embedding": v}
                    for i, v in enumerate(vectors)
                ],
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        listing = client.get("/v1/models?purpose=embedding")
        assert {m["id"] for m in listing.json()["data"]} == {
            "a/m",
            "test",
        }, listing.text
        assert client.get("/v1/models/a/m?purpose=embedding").json()[
            "supported_endpoints"
        ] == [PATH]
        assert "a/m" not in {
            row["id"] for row in client.get("/v1/models").json()["data"]
        }
        if service in {"ollama", "lmstudio", "gemini", "mistral"}:
            assert (
                client.post(PATH, json={"model": "a/m", "input": [1, 2]}).status_code
                == 400
            )
            assert (
                client.post(PATH, json={"model": "test", "input": [1, 2]}).status_code
                == 503
            )
        assert not calls
        for name in ["a/m", "test"]:
            result = client.post(
                PATH,
                json={
                    "model": name,
                    "input": ["hi", "hey"],
                    "dimensions": 2,
                    "encoding_format": "base64",
                },
            )
            assert result.status_code == 200, result.text
            body = result.json()
            assert body["model"] == name
            assert body["usage"] == {"prompt_tokens": 3, "total_tokens": 3}
            assert struct.unpack(
                "<ff", base64.b64decode(body["data"][1]["embedding"])
            ) == (0.25, 1)
        assert len(calls) == 2
    async with db.AsyncSession(storage) as session:
        records = (await session.exec(select(CostCall))).all()
        assert len(records) == 2
        assert all(row.operation == "embedding" for row in records)


@pytest.mark.parametrize("service", ["anthropic", "mistral", "fireworks", "custom"])
async def test_invalid_embedding_grants(storage, service):
    await configure(storage, service)

    def send(req):
        assert req.method == "GET"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "m", "active": False, "type": "embedding"},
                    {"id": "n", "type": "chat"},
                ]
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        assert client.get("/v1/models?purpose=embedding").json()["data"] == []
        assert (
            client.post(PATH, json={"model": "a/m", "input": "hi"}).status_code == 404
        )


async def test_dual_operation_and_negative_metadata(storage):
    await configure(storage, "custom")

    def send(req):
        assert req.method == "GET"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "dual",
                        "capabilities": {"completion_chat": True, "embeddings": True},
                    },
                    {
                        "id": "text-embedding-denied",
                        "capabilities": {"embeddings": False},
                    },
                    {"id": "plain"},
                ]
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        vectors = client.get("/v1/models?purpose=embedding").json()["data"]
        assert {v["id"] for v in vectors} == {"a/dual", "test"}
        chat = client.get("/v1/models").json()["data"]
        assert {"a/dual", "a/plain"} <= {v["id"] for v in chat}


async def test_mixed_vllm_no_unverified_vectors(storage):
    await configure(storage, "vllm")

    def send(req):
        assert req.method == "GET"
        if req.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={
                    "paths": {
                        "/v1/chat/completions": {"post": {}},
                        "/v1/embeddings": {"post": {}},
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [{"id": "m", "supported_tasks": ["embed"]}, {"id": "unknown"}]
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        rows = client.get("/v1/models?purpose=embedding").json()["data"]
        assert {v["id"] for v in rows} == {"a/m", "test"}


async def test_ollama_chat_does_not_probe_each_model(storage):
    await configure(storage, "ollama")

    def send(req):
        assert req.method == "GET"
        assert req.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    with TestClient(make(storage, send), headers=AUTH) as client:
        assert client.get("/v1/models/a/m").status_code == 200


async def test_gemini_registry_and_compatible_model_name(storage):
    base = await configure(storage, "gemini")

    def send(req):
        if req.url.path == "/v1beta/models":
            return httpx.Response(403)
        if req.method == "GET":
            assert str(req.url) == base + "/models"
            return httpx.Response(
                200, json={"data": [{"id": "models/gemini-embedding-001"}]}
            )
        assert str(req.url) == base + "/embeddings"
        assert json.loads(req.content) == {
            "model": "gemini-embedding-001",
            "input": "hi",
        }
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "gemini-embedding-001",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.5]}],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        name = "a/models/gemini-embedding-001"
        result = client.post(PATH, json={"model": name, "input": "hi"})
        assert result.status_code == 200, result.text
        assert result.json()["model"] == name


async def test_custom_openrouter_origin_uses_only_configured_catalog(storage):
    await configure(storage, "openrouter")
    async with db.AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        row.config = {
            **row.config,
            "providers": {
                **row.config["providers"],
                "a": {
                    "base_url": "https://proxy.example/v1",
                    "provider_id": "openrouter",
                },
            },
        }

    def send(req):
        assert str(req.url) == "https://proxy.example/v1/models/user"
        return httpx.Response(200, json={"data": [{"id": "m", "type": "embedding"}]})

    with TestClient(make(storage, send), headers=AUTH) as client:
        assert client.get("/v1/models/a/m?purpose=embedding").status_code == 200
