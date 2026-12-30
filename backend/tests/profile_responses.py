"""Opt-in ASGI latency check with a warm catalog and one mock POST per request."""

import asyncio
import json
import math
import os
from contextvars import ContextVar
from time import monotonic, perf_counter

import httpx
from identity.token_policy import Policy
from inference import routing
from observability.timeline import Timeline
from sqlalchemy import event
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import AUTH, make
from test_aliases import A, B
from test_native_api import OPENAI, RESP, events, output, upstream
from test_response_streaming import sse
from test_routing import seed, update_alias

POOL_PRE_PING = os.getenv("PROFILE_PRE_PING", "1") != "0"


async def test_profile_responses(storage, monkeypatch):
    phases = {
        name: []
        for name in (
            "admission_checkout",
            "settlement_checkout",
            "settlement_query",
            "settlement",
            "authorization_query",
            "admission",
            "after_checkout",
        )
    }
    mark = Timeline.mark
    checked_out = {}

    def observe_phase(self, name, start, end=None):
        finish = monotonic() if end is None else end
        phase = name
        # This profile admits and settles exactly one provider call per request.
        if name == "database_checkout":
            if self.id in checked_out:
                phase = "settlement_checkout"
                del checked_out[self.id]
            else:
                phase = "admission_checkout"
                checked_out[self.id] = finish
        elif name == "admission":
            phases["after_checkout"].append((finish - checked_out[self.id]) * 1000)
        if phase in phases:
            phases[phase].append((finish - start) * 1000)
        mark(self, name, start, end)

    monkeypatch.setattr(Timeline, "mark", observe_phase)
    count = int(os.getenv("PROFILE_REQUESTS", "100"))
    assert 1 <= count <= 1000
    mode = os.getenv("PROFILE_TOKENS", "shared")
    assert mode in ("shared", "independent")
    headers = [AUTH]
    await seed(storage, Policy())
    await update_alias(storage, strategy="failover", targets=[A, B], streaming=True)
    async with AsyncSession(storage) as session, session.begin():
        if mode == "independent":
            for i in range(1, 4):
                key = f"air_test{i}"
                headers.append({"Authorization": f"Bearer {key}"})
                session.add(
                    db.ApiToken(
                        owner="local",
                        issued_to="owner",
                        project="app",
                        digest=db.digest(key),
                        id=f"test{i}",
                        label=f"test{i}",
                        policy=Policy().model_dump(),
                    )
                )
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
    pings = 0
    ping = storage.dialect.do_ping

    def count_ping(connection):
        nonlocal pings
        pings += 1
        return ping(connection)

    monkeypatch.setattr(storage.dialect, "do_ping", count_ping)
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
        transport=httpx.ASGITransport(app=observe), base_url="http://test"
    ) as client:

        async def one(body, index):
            marks = []
            timing.set(marks)
            start = perf_counter()
            reply = await client.post(
                OPENAI, json=body, headers=headers[index % len(headers)]
            )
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
                    for i in range(5):
                        await one(body, i % concurrency)
                    samples = []
                    for values in phases.values():
                        values.clear()
                    calls = reads = pings = 0
                    start = perf_counter()
                    for offset in range(0, count, concurrency):
                        samples.extend(
                            await asyncio.gather(
                                *(
                                    one(body, i)
                                    for i in range(min(concurrency, count - offset))
                                )
                            )
                        )
                    elapsed = perf_counter() - start
                    assert calls == count
                    if model == "test":
                        assert 0 < reads <= count
                    assert not checked_out
                    assert all(len(values) == count for values in phases.values())
                    times, first = map(sorted, zip(*samples, strict=True))

                    def percentile(values, p):
                        return round(values[math.ceil(count * p) - 1], 3)

                    raw = {}
                    if os.getenv("PROFILE_SAMPLES") == "1":
                        raw = {"samples_ms": samples, "elapsed_s": elapsed}
                    print(
                        json.dumps(
                            {
                                "model": model,
                                "stream": stream,
                                "concurrency": concurrency,
                                "requests": count,
                                "tokens": min(concurrency, len(headers)),
                                "availability_queries": reads,
                                "pool_pre_ping": POOL_PRE_PING,
                                "health_queries": pings,
                                "phase_p50_ms": {
                                    name: percentile(sorted(values), 0.5)
                                    for name, values in phases.items()
                                },
                                "p50": percentile(times, 0.5),
                                "p95": percentile(times, 0.95),
                                "p99": percentile(times, 0.99),
                                **raw,
                                "ttft": percentile(first, 0.5) if stream else None,
                                "rps": round(count / elapsed, 2),
                            }
                        ),
                        flush=True,
                    )
