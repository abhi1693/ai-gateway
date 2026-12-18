"""Run the shipped HTTP-only router and a local recording endpoint without egress."""

import json
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

calls = []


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
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "text/event-stream" if data.get("stream") else "application/json",
        )
        self.end_headers()
        if data.get("stream"):
            self.wfile.write(
                b'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\ndata: [DONE]\n\n'
            )
        else:
            self.wfile.write(
                b'{"choices":[{"message":{"role":"assistant","content":"Hello"}}]}'
            )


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
        for _ in range(60):
            assert proc.poll() is None
            try:
                assert client.get("models").status_code == 401
                break
            except httpx.ConnectError:
                time.sleep(0.2)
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
        print("HTTP router, authentication, model discovery and SSE passed")
finally:
    proc.terminate()
    proc.wait(timeout=10)
    fixture.shutdown()
