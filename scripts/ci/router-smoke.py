"""Exercise the real image with two synthetic API accounts and no network."""

import asyncio
import json
import os
import secrets

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

token = "air_" + secrets.token_hex(32)


async def check(server):
    for _ in range(60):
        assert server.returncode is None
        try:
            async with connect(
                "ws://localhost:4501",
                proxy=None,
                additional_headers={
                    "Authorization": "Bearer " + token,
                    "X-AI-Provider": "one",
                },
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
                print("Router WebSocket, API credentials and protected methods passed")
                return
        except (OSError, InvalidStatus):
            await asyncio.sleep(0.25)
    raise RuntimeError("Router failed to accept account")


async def main():
    server = await asyncio.create_subprocess_exec(
        "/opt/codex/.venv/bin/python",
        "/smoke/fixture-router.py",
        env={**os.environ, "FIXTURE_API_TOKEN": token},
    )
    try:
        await asyncio.wait_for(check(server), 30)
    finally:
        if server.returncode is None:
            server.terminate()
        await asyncio.wait_for(server.wait(), 10)


if __name__ == "__main__":
    asyncio.run(main())
