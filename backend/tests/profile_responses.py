"""Opt-in ASGI latency check with a warm catalog and one mock POST per request."""

import asyncio
import json
import math
import os
from contextvars import ContextVar
from time import perf_counter

import database as db
import httpx
import routing
from sqlalchemy import event
from sqlmodel.ext.asyncio.session import AsyncSession
from test_alias_execution import AUTH, make
from test_aliases import A, B
from test_native_api import OPENAI, RESP, events, output, upstream
from test_response_streaming import sse
from test_routing import seed, update_alias
from token_policy import Policy


async def test_profile_responses(storage):
    count = int(os.getenv("PROFILE_REQUESTS", "100"))
    assert 1 <= count <= 1000
    await seed(storage, Policy())
    await update_alias(storage, strategy="failover", targets=[A, B], streaming=True)
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        cfg = json.loads(json.dumps(row.config))
        cfg["projects"]["app"].update(requests_per_minute=10000, concurrency=8)
        for provider in cfg["providers"].values():
            provider.update(
                provider_id="openai",
                base_url="https://api.openai.com/v1",
                concurrency=8,
            )
        row.config = cfg
    calls = 0
    reads = 0

    @event.listens_for(storage.sync_engine, "before_execute")
    def count_reads(conn, clause, multiparams, params, options):
        nonlocal reads
        if clause is routing.AVAILABILITY:
            reads += 1

    def provider(req):
        nonlocal calls
        if req.method == "GET":
            return upstream(req)
        calls += 1
        body = json.loads(req.content)
        assert body["input"] == "hi" and not body["store"]
        return (
            sse(events(False))
            if body.get("stream")
            else httpx.Response(200, json=output(False))
        )

    app = make(storage, provider)
    timing = ContextVar("timing")

    async def observe(scope, receive, send):
        marks = timing.get()

        async def forward(message):
            if not marks and b"response.output_text.delta" in message.get("body", b""):
                marks.append(perf_counter())
            await send(message)

        await app(scope, receive, forward)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=observe), base_url="http://test", headers=AUTH
    ) as client:

        async def one(body):
            marks = []
            timing.set(marks)
            start = perf_counter()
            reply = await client.post(OPENAI, json=body)
            end = perf_counter()
            assert reply.status_code == 200, reply.text
            if body["stream"]:
                assert marks and "response.completed" in reply.text
            else:
                assert reply.json()["output"][0]["content"][0]["text"] == "Hi"
            return (end - start) * 1000, (marks[0] - start) * 1000 if marks else 0

        for concurrency in (1, 4):
            for model in ("a/m", "test"):
                for stream in (False, True):
                    body = {**RESP, "model": model, "store": False, "stream": stream}
                    for _ in range(5):
                        await one(body)
                    samples = []
                    calls = reads = 0
                    start = perf_counter()
                    for offset in range(0, count, concurrency):
                        samples.extend(
                            await asyncio.gather(
                                *(
                                    one(body)
                                    for _ in range(min(concurrency, count - offset))
                                )
                            )
                        )
                    elapsed = perf_counter() - start
                    assert calls == count
                    if model == "test":
                        assert 0 < reads <= count
                    times, first = map(sorted, zip(*samples, strict=True))

                    def percentile(values, p):
                        return round(values[math.ceil(count * p) - 1], 3)

                    print(
                        json.dumps(
                            {
                                "model": model,
                                "stream": stream,
                                "concurrency": concurrency,
                                "requests": count,
                                "availability_queries": reads,
                                "p50": percentile(times, 0.5),
                                "p95": percentile(times, 0.95),
                                "ttft": percentile(first, 0.5) if stream else None,
                                "rps": round(count / elapsed, 2),
                            }
                        ),
                        flush=True,
                    )
