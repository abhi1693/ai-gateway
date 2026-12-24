"""Transcription through real workspace policies and synthetic upstreams."""

import base64
import json
from decimal import Decimal

import httpx
import pytest
from costs.receipts import estimate
from fastapi.testclient import TestClient
from media.transcription import PATH
from openai import OpenAI
from test_alias_execution import AUTH, Policy, make, seed
from test_embedding_providers import configure
from test_routing import update_alias
from test_speech import wav

FILES = {"file": ("private.wav", wav(), "audio/wav")}


@pytest.mark.parametrize(
    "service,model",
    [
        ("gemini", "gemini-transcribe-1"),
        ("openai", "gpt-4o-mini-transcribe"),
        ("groq", "whisper-large-v3-turbo"),
        ("mistral", "voxtral-mini-latest"),
        ("together", "openai/whisper-large-v3"),
        ("xai", "grok-voice-transcribe-2.0"),
        ("openrouter", "vendor/transcriber"),
        ("vllm", "local"),
        ("custom", "m"),
    ],
)
async def test_provider_transcription(storage, service, model):
    base = await configure(storage, service)

    def send(req):
        if req.method == "GET":
            if req.url.path == "/openapi.json":
                return httpx.Response(200, json={"paths": {PATH: {"post": {}}}})
            assert str(req.url) == base + (
                "/audio/transcriptions/models" if service == "openrouter" else "/models"
            )
            row = {"id": model}
            if service == "custom":
                row["supported_endpoints"] = [PATH]
            return httpx.Response(
                200, json=[row] if service == "together" else {"data": [row]}
            )
        if service == "gemini":
            assert str(req.url) == base.removesuffix("/openai") + "/interactions"
            data = json.loads(req.content)
            assert not data["store"]
            assert base64.b64decode(data["input"][0]["data"]) == wav()
            assert data["generation_config"]["transcription_config"][
                "language_codes"
            ] == ["en"]
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [{"type": "text", "text": "Hello"}],
                        }
                    ],
                },
            )
        assert str(req.url) == base + (
            "/stt" if service == "xai" else "/audio/transcriptions"
        )
        assert req.headers["content-type"].startswith("multipart/form-data;")
        assert wav() in req.content
        assert b"private.wav" not in req.content
        assert b'name="language"\r\n\r\nen' in req.content
        assert b'name="model"\r\n\r\n' + model.encode() + b"\r\n" in req.content
        return httpx.Response(200, json={"text": "Hello", "private": "secret"})

    with TestClient(make(storage, send), headers=AUTH) as c:
        target = "a/" + model
        detail = c.get("/v1/models/" + target + "?purpose=transcription")
        assert detail.status_code == 200, detail.text
        assert detail.json()["supported_endpoints"] == [PATH]
        result = c.post(PATH, data={"model": target, "language": "en"}, files=FILES)
        assert result.json() == {"text": "Hello"}, result.text
        trace = c.get("/v1/traces/" + result.headers["x-ai-trace-id"])
        assert trace.json()["outcome"] == "completed"
        assert "private.wav" not in trace.text
        assert "Hello" not in trace.text


async def test_transcription_alias(storage):
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": "m"} for n in ("a", "b")],
    )

    calls = []

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200,
                json={"data": [{"id": "m", "type": "transcription"}, {"id": "chat"}]},
            )
        assert wav() in req.content
        calls.append(req.url.host)
        if len(calls) == 1:
            raise httpx.ConnectError("offline", request=req)
        return httpx.Response(200, json={"text": "Hello"})

    with TestClient(make(storage, send), headers=AUTH) as c:
        assert {
            row["id"]
            for row in c.get("/v1/models?purpose=transcription").json()["data"]
        } == {"test", "a/m", "b/m"}
        assert "a/m" not in {row["id"] for row in c.get("/v1/models").json()["data"]}
        assert c.post(PATH, json={"model": "test"}).status_code == 415
        for data in (
            {"stream": "true"},
            {"response_format": "xml"},
            {"file_url": "https://example.org"},
        ):
            assert (
                c.post(PATH, data={"model": "test", **data}, files=FILES).status_code
                == 400
            )
        assert c.post(PATH, data={"model": "a/chat"}, files=FILES).status_code == 404
        assert (
            c.post(
                PATH,
                data={"model": "test"},
                files={"file": ("large.wav", bytes(5 * 1024**2 + 1))},
            ).status_code
            == 413
        )
        assert (
            c.post(
                PATH, data={"model": "test"}, files=[("file", FILES["file"])] * 2
            ).status_code
            == 400
        )
        invalid_language = c.post(
            PATH,
            data={"model": "test"},
            files={**FILES, "language": ("language.txt", b"en")},
        )
        assert invalid_language.status_code == 400
        assert not calls
        sdk = OpenAI(
            api_key=AUTH["Authorization"].split()[1],
            base_url="http://testserver/v1",
            http_client=c,
            max_retries=0,
        )
        assert (
            sdk.audio.transcriptions.create(
                model="test", file=FILES["file"], response_format="text"
            )
            == "Hello"
        )

        assert calls == ["a.example", "b.example"]


def test_duration_receipt():
    details = {
        "rates": [
            {
                "medium": "audio",
                "direction": "input",
                "unit": "minute",
                "usd": "0.006",
                "source": "test",
            }
        ],
        "day": "2026-01-01",
        "options": {"audio": 1},
        "units": {"seconds": 30},
    }
    receipt = estimate("transcription", details, False)
    assert receipt.state == "estimated"
    assert receipt.amount == Decimal("0.003")
    assert estimate("transcription", {**details, "units": {}}, False).state == "unknown"


@pytest.mark.parametrize(
    "service,model",
    [
        ("openai", "whisper-1"),
        ("groq", "whisper-large-v3"),
        ("together", "openai/whisper-large-v3"),
        ("custom", "translator"),
        ("vllm", "local"),
    ],
)
async def test_translation(storage, service, model):
    base = await configure(storage, service)
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": model} for n in ("a", "b")],
    )
    path = "/v1/audio/translations"
    target = "a/" + model

    def send(req):
        if req.method == "GET":
            if req.url.path == "/openapi.json":
                return httpx.Response(200, json={"paths": {path: {"post": {}}}})
            rows = [{"id": model}]
            if service == "custom":
                rows[0]["supported_endpoints"] = [path]
            if service != "vllm":
                rows.append({"id": "whisper-large-v3-turbo", "type": "transcription"})
            return httpx.Response(
                200, json=rows if service == "together" else {"data": rows}
            )
        assert str(req.url) == base + "/audio/translations"
        assert wav() in req.content
        assert b"private.wav" not in req.content
        assert b'name="language"' not in req.content
        return httpx.Response(200, json={"text": "Good morning", "secret": "private"})

    with TestClient(make(storage, send), headers=AUTH) as c:
        detail = c.get("/v1/models/" + target + "?purpose=translation")
        assert detail.status_code == 200, detail.text
        assert detail.json()["supported_endpoints"] == [path]
        assert [
            x["id"] for x in c.get("/v1/models?purpose=translation").json()["data"]
        ] == [target, "test"]
        assert (
            c.post(
                path, data={"model": target, "language": "fr"}, files=FILES
            ).status_code
            == 400
        )
        result = c.post(path, data={"model": target}, files=FILES)
        assert result.json() == {"text": "Good morning"}, result.text
        assert (
            c.post(
                path, data={"model": "test", "response_format": "text"}, files=FILES
            ).text
            == "Good morning"
        )
        if service != "vllm":
            assert (
                c.post(
                    path, data={"model": "a/whisper-large-v3-turbo"}, files=FILES
                ).status_code
                == 404
            )
