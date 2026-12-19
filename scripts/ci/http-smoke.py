"""Run the shipped HTTP-only router and a local recording endpoint without egress."""

import json
import os
import secrets
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

calls = []
entered, release = threading.Event(), threading.Event()
os.environ["CREDENTIAL_ENCRYPTION_KEY"] = Fernet.generate_key().decode()


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path == "/v1/models"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"fixture"}]}')

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        assert not self.headers.get("Authorization")
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert data["model"] == "fixture"
        calls.append(data)
        if data["messages"][-1]["content"] == "drain":
            entered.set()
            assert release.wait(10)
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "text/event-stream" if data.get("stream") else "application/json",
        )
        self.end_headers()
        if data.get("stream"):
            self.wfile.write(
                b'data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            )
        elif data.get("response_format"):
            result = {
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
            self.wfile.write(json.dumps(result).encode())
        else:
            self.wfile.write(
                b'{"choices":[{"message":{"role":"assistant","content":"Hello"},"finish_reason":"stop"}]}'
            )


def ready(proc, client):
    for _ in range(60):
        assert proc.poll() is None
        try:
            assert client.get("models").status_code == 401
            return
        except httpx.ConnectError:
            time.sleep(0.2)
    raise AssertionError("Router did not start")


fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
threading.Thread(target=fixture.serve_forever, daemon=True).start()
token = "air_" + secrets.token_hex(32)
Path("/tmp/token").write_text(token)
proc = subprocess.Popen(
    [
        "/opt/codex/.venv/bin/python",
        "/smoke/fixture-router.py",
        str(fixture.server_port),
    ]
)
try:
    with httpx.Client(
        base_url="http://localhost:4501/v1/",
        trust_env=False,
    ) as client:
        ready(proc, client)
        client.headers["Authorization"] = "Bearer " + token
        assert client.get("models").json()["data"][0]["id"] == "provider/local/fixture"
        request = {
            "model": "provider/local/fixture",
            "messages": [{"role": "user", "content": "Hello"}],
        }
        assert (
            client.post("chat/completions", json=request).json()["choices"][0][
                "message"
            ]["content"]
            == "Hello"
        )
        response = client.post("chat/completions", json={**request, "stream": True})
        assert "Hello" in response.text and response.text.endswith("data: [DONE]\n\n")
        assert len(calls) == 2
        case = {**request, "model": "route/extract", "max_calls": 1}
        check = client.post("chat/completions/validate", json=case)
        assert check.json()["valid"] and len(calls) == 2
        headers = {"Idempotency-Key": "test", "X-AI-Trace": "true"}
        response = client.post("chat/completions", headers=headers, json=case)
        assert response.status_code == 200, response.status_code
        assert response.json()["routing"]["total_tokens"] == 35
        assert "max_calls" not in calls[-1] and calls[-1]["model"] == "fixture"
        duplicate = client.post("chat/completions", headers=headers, json=case)
        assert duplicate.status_code == 409 and len(calls) == 3
        feedback = client.post(
            "feedback",
            json={"trace_id": response.headers["X-AI-Trace-ID"], "accepted": True},
        )
        assert feedback.is_success
        assert client.get("traces").json()["quality"][0]["accepted"] == 1
        # Keep a real upstream write in flight through SIGTERM. Wait until
        # readiness is withdrawn before allowing it to finish.
        inflight = {**case, "messages": [{"role": "user", "content": "drain"}]}
        with ThreadPoolExecutor(1) as pool:
            active = pool.submit(
                client.post,
                "chat/completions",
                json=inflight,
                headers={"Idempotency-Key": "drain"},
                timeout=15,
            )
            try:
                assert entered.wait(5)
                proc.terminate()
                for _ in range(50):
                    try:
                        if (
                            client.get("http://127.0.0.1:4502/readyz").status_code
                            == 503
                        ):
                            break
                    except httpx.TransportError:
                        break
                    time.sleep(0.05)
                else:
                    raise AssertionError("Readiness never withdrawn")
            finally:
                release.set()
            completed = active.result()
            assert completed.status_code == 200
            assert proc.wait(timeout=18) == 0
    # Restart the unmodified entry point against the same database.
    proc = subprocess.Popen(
        ["/opt/codex/.venv/bin/python", "/opt/codex/gateway.py", "router"]
    )
    with httpx.Client(base_url="http://localhost:4501/v1/", trust_env=False) as client:
        ready(proc, client)
        client.headers["Authorization"] = "Bearer " + token
        duplicate = client.post(
            "chat/completions", headers={"Idempotency-Key": "drain"}, json=inflight
        )
        assert (
            duplicate.status_code == 409
            and duplicate.headers["x-should-retry"] == "false"
        )
        assert (
            duplicate.json()["error"]["code"] == "duplicate_request" and len(calls) == 4
        )
        history = client.get("traces").json()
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
finally:
    proc.terminate()
    proc.wait(timeout=10)
    fixture.shutdown()
