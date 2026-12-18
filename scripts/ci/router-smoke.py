"""Exercise the real image with two synthetic API accounts and no network."""

import asyncio
import json
import os
import secrets
import ssl
import subprocess
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

root = Path("/tmp")
cert = "/run/smoke-tls/cert.pem"
config = root / "router.toml"
config.write_text(f'cert="{cert}"\nkey="/run/smoke-tls/key.pem"\n')
for name in ("one", "two"):
    (root / name).write_text("sk-test-" + secrets.token_hex(24))
    with config.open("a") as f:
        f.write(f'[accounts.{name}]\nauth="api"\napi_key_file="/tmp/{name}"\n')
token = secrets.token_hex(32)
(root / "token").write_text(token)
with config.open("a") as f:
    f.write('[projects.test]\ncodex=true\ntoken_file="/tmp/token"\n')
os.environ["ROUTER_CONFIG"] = str(config)
server = subprocess.Popen(["sh", "/opt/codex/entrypoint.sh", "router"])


async def check():
    tls = ssl.create_default_context(cafile=cert)
    for i in range(60):
        assert server.poll() is None
        try:
            async with connect(
                "wss://localhost:4501",
                ssl=tls,
                proxy=None,
                additional_headers={"Authorization": "Bearer " + token},
            ) as ws:

                async def rpc(i, method, params):
                    await ws.send(
                        json.dumps({"id": i, "method": method, "params": params})
                    )
                    async for msg in ws:
                        reply = json.loads(msg)
                        if reply.get("id") == i:
                            return reply

                assert "result" in await rpc(
                    1, "initialize", {"clientInfo": {"name": "test", "version": "1"}}
                )
                await ws.send('{"method":"initialized"}')
                assert (await rpc(2, "account/read", {"refreshToken": False}))[
                    "result"
                ]["account"]["type"] == "apiKey"
                assert "error" in await rpc(
                    3, "account/rateLimitResetCredit/consume", {}
                )
                assert "error" in await rpc(4, "account/logout", {})
                assert "error" in await rpc(
                    5, "turn/start", {"threadId": "foreign", "input": [{}]}
                )
                result = await rpc(
                    6,
                    "thread/start",
                    {
                        "ephemeral": True,
                        "sandbox": "read-only",
                        "approvalPolicy": "never",
                    },
                )
                thread = result["result"]["thread"]["id"]
                assert "result" in await rpc(
                    7, "thread/unsubscribe", {"threadId": thread}
                )
                print("Router TLS, API credentials and protected methods passed")
                return
        except (OSError, InvalidStatus):
            await asyncio.sleep(0.25)
    raise RuntimeError("Router failed to accept account")


try:
    asyncio.run(asyncio.wait_for(check(), 30))
finally:
    server.terminate()
    server.wait(timeout=10)
