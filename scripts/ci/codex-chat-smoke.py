"""Exercise FastAPI -> pool -> real CLI -> offline Responses fixture."""

import asyncio
import time

import httpx
from gateway import gateway, token
from pool import Account, Limits, Pool
from settings import Settings


async def main():
    cfg = Settings(
        cert="fixture",
        key="fixture",
        accounts={"test": {}},
        codex_models={"chat": "mock-model"},
        projects={"dev": {"models": ["chat"], "token_file": "fixture", "pin": "test"}},
    )
    account = Account(
        "test", "ws://127.0.0.1:4500", limits=Limits(False), checked=time.monotonic()
    )
    pool = Pool([account], "/tmp/resets.sqlite", True)
    auth = token("x" * 32)
    api = gateway(cfg, {auth: "dev"}, pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api),
        base_url="https://fixture",
        headers={"Authorization": auth.decode()},
    ) as client:
        for stream in (False, True):
            # The fixture CLI has no authenticated quota service. Seed each synthetic turn.
            account.limits = Limits(False)
            account.checked = time.monotonic()
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "chat",
                    "stream": stream,
                    "messages": [
                        {"role": "system", "content": "Answer succinctly."},
                        {"role": "user", "content": "Return Done"},
                    ],
                },
            )
            assert response.status_code == 200, response.text
            if stream:
                assert response.text.count("Done") == 1 and response.text.endswith(
                    "data: [DONE]\n\n"
                )
            else:
                assert response.json()["choices"][0]["message"]["content"] == "Done"
            assert account.active == 0


asyncio.run(main())
