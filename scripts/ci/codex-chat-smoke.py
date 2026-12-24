"""Exercise FastAPI -> pool -> real CLI -> offline Responses fixture."""

import asyncio
import time

import httpx
from config.settings import Settings
from gateway import gateway
from inference.pool import Account, Limits, Pool

from catalog import codex_models


async def main():
    cfg = Settings(
        accounts={"test": {}},
        features={"test": {"defaults": {"web_search": True}}},
        projects={"dev": {"providers": ["codex"], "pin": "test"}},
    )
    account = Account(
        "test", "ws://127.0.0.1:4500", limits=Limits(False), checked=time.monotonic()
    )
    model = next(
        name
        for name, status in (await codex_models(account)).items()
        if status != "hidden"
    )
    pool = Pool([account], ledger=None, auto_reset=False)
    app = gateway(cfg, pool)

    async def api(scope, receive, send):
        scope["router_project"] = "dev"
        await app(scope, receive, send)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api),
        base_url="https://fixture",
    ) as client:
        for stream in (False, True):
            # The fixture CLI has no authenticated quota service. Seed each synthetic turn.
            account.limits = Limits(False)
            account.checked = time.monotonic()
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "test/" + model,
                    "stream": stream,
                    "web_search_options": {},
                    "messages": [
                        {"role": "system", "content": "Answer succinctly."},
                        {"role": "user", "content": "Return Done"},
                    ],
                },
            )
            assert response.status_code == 200, response.text
            if stream:
                assert '"web_search_calls": 1' in response.text, response.text
                assert response.text.count("Done") == 1 and response.text.endswith(
                    "data: [DONE]\n\n"
                )
            else:
                assert response.json()["web_search_calls"] == 1, response.text
                assert response.json()["choices"][0]["message"]["content"] == "Done"
            assert account.active == 0


asyncio.run(main())
