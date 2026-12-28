"""Exercise the static export, workspace auth, durable history and real gateway together."""

import asyncio
import json
import subprocess
from pathlib import Path

import httpx
from browser_support import run_browser
from test_playground import PROVIDER, respond
from test_speech import wav

ARTICLE = """Here is a compact example.

```python
def average(values):
    return sum(values) / len(values)
```

| Input | Result |
| --- | --- |
| 2, 6 | **4** |

[Documentation](https://example.org/docs) · ![Remote image](https://invalid.test/tracker.png)
<script>window.danger=true</script>"""


def check_playground(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as client:
        assert idp.login(client, "writer", register=True).status_code == 303
        path = "/api/workspace"
        client.headers.update(
            {"origin": origin, "X-CSRF-Token": client.get(path).json()["csrf_token"]}
        )
        client.post(
            path + "/providers/first", json={**PROVIDER, "api_key": "fixture-secret"}
        ).raise_for_status()
        client.post(
            path + "/providers/native",
            json={
                "provider_id": "openai",
                "method": "api_key",
                "api_key": "fixture-secret",
            },
        ).raise_for_status()
        token = (
            client.post(
                path + "/tokens",
                json={
                    "name": "Studio",
                    "policy": {
                        "models": ["m", "speaker", "listener", "other-listener"]
                    },
                },
            )
            .raise_for_status()
            .json()["token"]
        )
        workspace = client.headers["X-Workspace-ID"]
        root = "/o/" + client.get("/api/account").json()["account"]["id"]
        assert client.get(f"{root}/w/{workspace}/jobs/add").status_code == 404
        # No session POST route. The mounted inference API requires a bearer token.
        assert client.post(path + "/jobs", json={}).status_code == 401
        # The browser receives a job ID and a session, never the application key.
        job = (
            client.post(
                "/v1/jobs",
                headers={
                    "Authorization": "Bearer " + token,
                    "Idempotency-Key": "browser-api-job",
                },
                json={
                    "model": "first/m",
                    "messages": [
                        {"role": "system", "content": "Private system message."},
                        {"role": "user", "content": "A job created by a client."},
                    ],
                },
            )
            .raise_for_status()
            .json()
        )
        subprocess.run(
            ["node", "tests/playground-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {
                    "origin": origin,
                    "workspace": workspace,
                    "job": job["id"],
                    "organization": client.get("/api/account").json()["account"]["id"],
                    "cookies": dict(client.cookies),
                }
            ),
            text=True,
            check=True,
            timeout=110,
        )


class SlowStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'data: {"choices":[{"index":0,"delta":{"content":"Started slowly"},"finish_reason":null}]}\n\n'
        await asyncio.sleep(30)
        yield b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


async def test_playground_browser(storage, monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://search.invalid")

    async def search(text):
        assert text == "Give me a short example."
        return [
            {
                "title": "Search fixture",
                "url": "https://example.org/docs",
                "snippet": "test snippet",
            }
        ]

    monkeypatch.setattr("inference.searxng.search", search)
    calls = []

    async def handler(req):
        if req.url.host == "api.openai.com":
            if req.method == "GET":
                return httpx.Response(
                    200,
                    json={"data": [{"id": "m", "capabilities": {"web_search": True}}]},
                )
            assert req.url.path == "/v1/responses"
            assert json.loads(req.content)["tools"] == [{"type": "web_search"}]
            response = {
                "status": "completed",
                "output": [
                    {
                        "type": "web_search_call",
                        "id": "ws_1",
                        "status": "completed",
                        "action": {"type": "search", "queries": ["native query"]},
                    },
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "Hosted result",
                                "annotations": [
                                    {
                                        "type": "url_citation",
                                        "url": "https://example.org/native",
                                        "title": "Native source",
                                        "start_index": 0,
                                        "end_index": 13,
                                    }
                                ],
                            }
                        ],
                    },
                ],
                "usage": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13},
            }
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text="data: "
                + json.dumps({"type": "response.completed", "response": response})
                + "\n\n",
            )
        if req.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "m"},
                        {"id": "listener", "type": "transcription"},
                        {"id": "other-listener", "type": "transcription"},
                        {
                            "id": "speaker",
                            "type": "speech",
                            "voices": ["alpha", "beta"],
                            "response_formats": ["wav"],
                            "supported_parameters": {
                                "speed": {"min": 0.25, "max": 4},
                                "instructions": {},
                            },
                        },
                    ]
                },
            )
        if req.url.path == "/v1/audio/transcriptions":
            assert b"audio.wav" in req.content and b"audio/wav" in req.content
            upload = wav() in req.content
            if not upload:
                import io
                import wave

                assert b"other-listener" in req.content
                with wave.open(
                    io.BytesIO(req.content[req.content.index(b"RIFF") :])
                ) as audio:
                    assert audio.getframerate() == 16000
                    assert audio.getnchannels() == 1
                    assert audio.getsampwidth() == 2
                    assert audio.getnframes() > 8000
            assert b"listener" in req.content and b"private.wav" not in req.content
            assert "cookie" not in req.headers and "x-csrf-token" not in req.headers
            return httpx.Response(
                200,
                json={"text": "File transcript" if upload else "Microphone transcript"},
            )
        if req.url.path == "/v1/audio/speech":
            assert json.loads(req.content) == {
                "input": "Hello world",
                "model": "speaker",
                "voice_id": "beta",
                "response_format": "wav",
            }
            return httpx.Response(
                200, content=wav(), headers={"content-type": "audio/wav"}
            )
        if req.url.path == "/v1/responses":
            from test_native_api import events, output
            from test_response_streaming import sse

            data = json.loads(req.content)
            if data.get("stream"):
                return sse(events(False))
            if data["input"][-1]["content"] == "Cancel in background":
                await asyncio.sleep(20)
            assert data["input"][-2]["content"] == "Hi"
            assert data["text"]["format"]["schema"]["required"] == ["answer"]
            result = output(False)
            result["output"][0]["content"][0]["text"] = '{"answer":"Background reply"}'
            return httpx.Response(200, json=result)
        response = respond(req)
        if req.method != "POST":
            return response
        body = json.loads(req.content)
        calls.append(body)
        content = body["messages"][-1]["content"]
        if content == "Stop before headers":
            assert not body.get("stream")
            await asyncio.sleep(20)
            return response
        if content == "Slow reply":
            assert body["stream"] is True
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=SlowStream()
            )
        if (
            content
            == "Show me a Python function that calculates the average of a list."
        ):
            assert not body.get("stream")
            result = response.json()
            result["choices"][0]["message"]["content"] = ARTICLE
            return httpx.Response(200, json=result)
        return response

    await run_browser(storage, monkeypatch, handler, check_playground)
    source = [
        c for c in calls if c["messages"][-1]["content"] == "A job created by a client."
    ]
    assert len(source) == 1
    calls = [c for c in calls if c not in source]
    assert calls[-1]["messages"] == [
        {"role": "user", "content": "A job created by a client."},
        {"role": "assistant", "content": "A reply 🦊"},
        {"role": "user", "content": "Continue that thought."},
    ]
    assert calls[0]["stream"] is True
    assert calls[0]["messages"][0]["content"].startswith("Give me a short example.")
    assert "test snippet" in calls[0]["messages"][0]["content"]
    assert calls[1]["messages"][1]["content"] == "Give me a short example."
    assert [msg["role"] for msg in calls[1]["messages"]] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert calls[1]["messages"][0]["content"] == "Use plain language."
    assert calls[2]["messages"] == calls[1]["messages"]
    assert "temperature" not in calls[1] and calls[2]["temperature"] == 0.3
    (attachment,) = [
        call for call in calls if "notes.txt" in call["messages"][-1]["content"]
    ]
    assert not attachment.get("stream")
    assert "notes.txt" in attachment["messages"][-1]["content"]
    assert "Project checkpoint 4298" in attachment["messages"][-1]["content"]
    assert sum(c["messages"][-1]["content"] == "Slow reply" for c in calls) == 1
