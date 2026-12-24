"""Speech discovery, exact provider payloads and binary delivery without paid calls."""

import base64
import io
import json
import wave

import httpx
import pytest
from costs.models import CostCall
from fastapi.testclient import TestClient
from openai import OpenAI
from sqlmodel import select
from storage import database as db
from test_alias_execution import AUTH, Policy, make, seed
from test_embedding_providers import configure
from test_routing import update_alias

PATH = "/v1/audio/speech"
PCM = b"\x00\x01" * 120
MP3 = b"\xff\xfb\x90\x00" + bytes(413)
BODY = {"model": "a/m", "input": "Hi", "voice": "alloy", "response_format": "wav"}


def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(24000)
        file.writeframes(PCM)
    return out.getvalue()


def streaming_wav():
    raw = wav()
    unknown = b"\xff" * 4
    return raw[:4] + unknown + raw[8:40] + unknown + raw[44:]


@pytest.mark.parametrize(
    "service,model",
    [
        ("openai", "gpt-4o-mini-tts"),
        ("groq", "canopylabs/orpheus-v1-english"),
        ("openrouter", "vendor/voice"),
        ("mistral", "voxtral-mini-tts-2603"),
        ("gemini", "gemini-3.8-flash-tts"),
        ("xai", "grok-tts"),
        ("together", "hexgrad/Kokoro-82M"),
        ("custom", "m"),
        ("vllm", "m"),
    ],
)
async def test_provider_speech(storage, service, model):
    base = await configure(storage, service)
    if service == "gemini":
        async with db.AsyncSession(storage) as session, session.begin():
            row = await session.get(db.Workspace, "local")
            row.credentials = {"a": db.seal("local", "a", base, "test-google")}

    def send(req):
        if req.method == "GET":
            assert str(req.url) == base + (
                "/audio/speech/models" if service == "openrouter" else "/models"
            )
            row = {"id": model}
            if service == "openrouter":
                row["output_modalities"] = [
                    {
                        "type": "speech",
                        "supported_parameters": {
                            "response_format": {
                                "type": "enum",
                                "values": ["wav", "pcm"],
                            },
                            "voice": {"values": ["reader", "reader"]},
                            "speed": {"type": "range", "min": 0.5, "max": 1.5},
                        },
                    }
                ]
            if model == "m":
                row["supported_endpoints"] = [PATH]
            return httpx.Response(
                200, json=[row] if service == "together" else {"data": [row]}
            )
        data = json.loads(req.content)
        if service == "gemini":
            assert req.url.path.endswith("/models/" + model + ":generateContent")
            assert data["contents"][0]["parts"] == [{"text": "Hi"}]
            assert "authorization" not in req.headers
            assert req.headers["x-goog-api-key"]
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "audio/L16;codec=pcm;rate=24000",
                                            "data": base64.b64encode(PCM).decode(),
                                        }
                                    }
                                ]
                            },
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 3},
                },
            )
        if service == "xai":
            assert str(req.url) == base + "/tts"
            assert data == {
                "text": "Hi",
                "voice_id": "alloy",
                "output_format": {"codec": "wav"},
            }
        else:
            assert str(req.url) == base + "/audio/speech"
            expected = {**BODY, "model": model}
            if service == "mistral":
                expected["voice_id"] = expected.pop("voice")
            assert data == expected
        return httpx.Response(
            200,
            content=streaming_wav() if service == "openai" else wav(),
            headers={"Content-Type": "audio/wav"},
        )

    with TestClient(make(storage, send), headers=AUTH) as c:
        target = "a/" + model
        detail = c.get("/v1/models/" + target + "?purpose=speech")
        assert detail.status_code == 200, detail.text
        assert detail.json()["supported_endpoints"] == [PATH]
        voices = detail.json()["capabilities"][0]["voices"]
        expected_voice = {
            "openai": "marin",
            "groq": "autumn",
            "gemini": "Kore",
            "mistral": "en_paul_neutral",
            "xai": "eve",
            "together": "af_heart",
            "openrouter": "reader",
        }.get(service)
        if expected_voice:
            assert expected_voice in voices
        else:
            assert voices == []
        assert detail.json()["voices"] == sorted(set(voices))
        assert "wav" in detail.json()["capabilities"][0]["audio_formats"]
        if service == "openrouter":
            caps = detail.json()["capabilities"][0]
            assert caps["audio_formats"] == ["wav"]
            assert caps["speed_range"] == [
                0.5,
                1.5,
            ]
            for invalid in ({"speed": 2}, {"response_format": "mp3"}):
                assert (
                    c.post(PATH, json={**BODY, "model": target, **invalid}).status_code
                    == 400
                )
        response = c.post(PATH, json={**BODY, "model": target})
        assert response.status_code == 200, response.text[:300]
        assert response.content == wav()
        assert response.headers["content-type"] == "audio/wav"
        trace = response.headers["x-ai-trace-id"]
        summary = c.get(f"/v1/traces/{trace}").json()
        assert summary["trace_id"] == trace
        assert summary["outcome"] == "completed"
    async with db.AsyncSession(storage) as session:
        call = (await session.exec(select(CostCall))).one()
        assert call.operation == "audio"


async def test_speech_alias_and_sdk(storage):
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": n, "model": "m"} for n in ("a", "b")],
    )

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "m",
                            "type": "speech",
                            "voices": ["shared", req.url.host],
                        },
                        {"id": "chat", "output_modalities": ["text", "audio"]},
                    ]
                },
            )
        assert req.url.path.endswith("/audio/speech")
        assert json.loads(req.content) == {**BODY, "model": "m"}
        return httpx.Response(200, content=wav(), headers={"Content-Type": "audio/wav"})

    with TestClient(make(storage, send), headers=AUTH) as c:
        rows = c.get("/v1/models?purpose=speech").json()["data"]
        assert {row["id"]: row["voices"] for row in rows} == {
            "a/m": ["a.example", "shared"],
            "b/m": ["b.example", "shared"],
            "test": ["shared"],
        }
        assert "a/m" not in {r["id"] for r in c.get("/v1/models").json()["data"]}
        sdk = OpenAI(
            api_key=AUTH["Authorization"].split()[1],
            base_url="http://testserver/v1",
            http_client=c,
            max_retries=0,
        )
        assert sdk.audio.speech.create(**{**BODY, "model": "test"}).content == wav()


async def test_errors_and_mp3(storage):
    await configure(storage, "openai")

    def send(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "tts-1"}]})
        data = json.loads(req.content)
        assert data["response_format"] == "mp3"
        return httpx.Response(
            200,
            content=MP3 if data["input"] == "Hi" else b"bad",
            headers={"Content-Type": "audio/mpeg"},
        )

    body = {"model": "a/tts-1", "input": "Hi", "voice": "alloy"}
    with TestClient(make(storage, send), headers=AUTH) as c:
        for change in (
            {"input": ""},
            {"voice": {}},
            {"response_format": "bogus"},
            {"instructions": "whisper"},
            {"speed": 0},
            {"stream_format": "sse"},
        ):
            assert c.post(PATH, json={**body, **change}).status_code == 400
        assert c.post(PATH, json={**body, "input": "bad"}).status_code == 502
        assert c.post(PATH, json=body).content == MP3


async def test_vllm_speech_only_server(storage):
    base = await configure(storage, "vllm")

    def send(req):
        if str(req.url) == base + "/models":
            return httpx.Response(200, json={"data": [{"id": "local"}]})
        assert str(req.url) == base.removesuffix("/v1") + "/openapi.json"
        return httpx.Response(200, json={"paths": {PATH: {"post": {}}}})

    with TestClient(make(storage, send), headers=AUTH) as c:
        detail = c.get("/v1/models/a/local?purpose=speech")
        assert detail.json()["supported_endpoints"] == [PATH]


async def test_dual_speech_catalog_and_alias_policy(storage):
    await seed(storage, Policy())
    await update_alias(storage, structured_output="require")

    def send(req):
        assert req.method == "GET"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "m", "supports_chat": True, "supported_endpoints": [PATH]}
                ]
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as c:
        assert "a/m" in {r["id"] for r in c.get("/v1/models").json()["data"]}
        assert {r["id"] for r in c.get("/v1/models?purpose=speech").json()["data"]} == {
            "a/m",
            "b/m",
        }
        res = c.post(PATH, json={**BODY, "model": "test"})
        assert res.status_code == 400
        assert res.json()["error"]["code"] == "incompatible_speech_alias"


def test_streaming_wav_skips_metadata_and_rejects_partial_frames():
    from media.audio_delivery import finalize_wav

    raw = streaming_wav()
    metadata = b"JUNK\x05\x00\x00\x00data!\x00"
    result = finalize_wav(raw[:36] + metadata + raw[36:])
    assert int.from_bytes(result[4:8], "little") == len(result) - 8
    with wave.open(io.BytesIO(result)) as audio:
        assert audio.readframes(audio.getnframes()) == PCM
    assert finalize_wav(wav()) == wav()
    with pytest.raises(ValueError):
        finalize_wav(raw[:-1])
    with pytest.raises(ValueError):
        finalize_wav(raw[:44])
    with pytest.raises(ValueError):
        finalize_wav(raw[:12] + raw[36:])  # No fmt chunk.
    with pytest.raises(ValueError):
        finalize_wav(raw[:32] + bytes(2) + raw[34:])  # Zero block alignment.
