"""Run the shipped HTTP-only router and a local recording endpoint without egress."""

import asyncio
import os
import secrets
import socket

import httpx
import uvicorn
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request, Response

CHAT_COMPLETIONS = "chat/completions"

calls = []
entered, release = asyncio.Event(), asyncio.Event()
token = "air_" + secrets.token_hex(32)
fixture = FastAPI()


@fixture.get("/v1/models")
async def models():
    return {"data": [{"id": "fixture"}]}


@fixture.post("/v1/chat/completions")
async def chat(request: Request):
    assert "authorization" not in request.headers
    data = await request.json()
    assert data["model"] == "fixture"
    calls.append(data)
    if data["messages"][-1]["content"] == "drain":
        entered.set()
        await asyncio.wait_for(release.wait(), 10)
    if data.get("stream"):
        return Response(
            b'data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
            media_type="text/event-stream",
        )
    if data.get("response_format"):
        return {
            "model": "fixture",
            "choices": [
                {
                    "message": {"role": "assistant", "content": '{"id":"smoke"}'},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 30,
                "completion_tokens": 5,
                "total_tokens": 35,
            },
        }
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": "Hello"},
                "finish_reason": "stop",
            }
        ]
    }


async def ready(proc, client):
    for _ in range(60):
        assert proc.returncode is None
        try:
            assert (await client.get("models")).status_code == 401
            return
        except httpx.ConnectError:
            await asyncio.sleep(0.2)
    raise AssertionError("Router did not start")


async def wait_for_drain(client):
    for _ in range(50):
        try:
            response = await client.get("http://127.0.0.1:4502/readyz")
        except httpx.TransportError:
            return
        if response.status_code == 503:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Readiness never withdrawn")


async def exercise(proc):
    async with httpx.AsyncClient(
        base_url="http://localhost:4501/v1/", trust_env=False
    ) as client:
        await ready(proc, client)
        client.headers["Authorization"] = "Bearer " + token
        assert (await client.get("models")).json()["data"][0]["id"] == "local/fixture"
        request = {
            "model": "local/fixture",
            "messages": [{"role": "user", "content": "Hello"}],
        }
        assert (await client.post(CHAT_COMPLETIONS, json=request)).json()["choices"][0][
            "message"
        ]["content"] == "Hello"
        response = await client.post(CHAT_COMPLETIONS, json={**request, "stream": True})
        assert "Hello" in response.text and response.text.endswith("data: [DONE]\n\n")
        assert len(calls) == 2
        case = {**request, "model": "extract", "max_calls": 1}
        check = await client.post("chat/completions/validate", json=case)
        assert check.json()["valid"] and len(calls) == 2
        headers = {"Idempotency-Key": "test", "X-AI-Trace": "true"}
        response = await client.post(CHAT_COMPLETIONS, headers=headers, json=case)
        assert response.status_code == 200, response.status_code
        assert response.json()["routing"]["total_tokens"] == 35
        assert "max_calls" not in calls[-1] and calls[-1]["model"] == "fixture"
        duplicate = await client.post(CHAT_COMPLETIONS, headers=headers, json=case)
        assert duplicate.status_code == 409 and len(calls) == 3
        feedback = await client.post(
            "feedback",
            json={"trace_id": response.headers["X-AI-Trace-ID"], "accepted": True},
        )
        assert feedback.is_success
        assert (await client.get("traces")).json()["quality"][0]["accepted"] == 1
        # Keep a real upstream write in flight through SIGTERM. Wait until
        # readiness is withdrawn before allowing it to finish.
        inflight = {**case, "messages": [{"role": "user", "content": "drain"}]}
        active = asyncio.create_task(
            client.post(
                CHAT_COMPLETIONS,
                json=inflight,
                headers={"Idempotency-Key": "drain"},
                timeout=15,
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), 5)
            proc.terminate()
            await wait_for_drain(client)
        finally:
            release.set()
        completed = await active
        assert completed.status_code == 200
        assert await asyncio.wait_for(proc.wait(), 18) == 0
        return inflight, completed


async def restart(proc, inflight, completed):
    async with httpx.AsyncClient(
        base_url="http://localhost:4501/v1/", trust_env=False
    ) as client:
        await ready(proc, client)
        client.headers["Authorization"] = "Bearer " + token
        duplicate = await client.post(
            CHAT_COMPLETIONS, headers={"Idempotency-Key": "drain"}, json=inflight
        )
        assert (
            duplicate.status_code == 409
            and duplicate.headers["x-should-retry"] == "false"
        )
        assert (
            duplicate.json()["error"]["code"] == "duplicate_request" and len(calls) == 4
        )
        history = (await client.get("traces")).json()
        assert history["quality"][0]["accepted"] == 1
        trace = next(
            r
            for r in history["data"]
            if r["trace_id"] == completed.headers["x-ai-trace-id"]
        )
        assert trace["total_tokens"] == 35 and trace["outcome"] == "completed"
        print(
            "HTTP discovery, SSE, validation, duplicate protection, feedback and drain/restart passed"
        )


async def main():
    os.environ["CREDENTIAL_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    server = uvicorn.Server(
        uvicorn.Config(fixture, ws="none", access_log=False, log_level="error")
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "/opt/codex/.venv/bin/python",
                "/smoke/fixture-router.py",
                str(sock.getsockname()[1]),
                env={**os.environ, "FIXTURE_API_TOKEN": token},
            )
            inflight, completed = await exercise(proc)
            # Restart the unmodified entry point against the same database.
            proc = await asyncio.create_subprocess_exec(
                "/opt/codex/.venv/bin/python", "/opt/codex/gateway.py", "router"
            )
            await restart(proc, inflight, completed)
        finally:
            server.should_exit = True
            if proc and proc.returncode is None:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 10)
            await asyncio.wait_for(task, 5)


if __name__ == "__main__":
    asyncio.run(main())
