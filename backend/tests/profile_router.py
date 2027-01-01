"""Opt-in local ASGI performance check. Run bash scripts/test-postgres.sh --profile."""

import asyncio
import gc
import json
import math
import os
import time
import tracemalloc
from collections import Counter
from contextlib import asynccontextmanager

import httpx
from api import console
from catalog_sync import public_models
from catalog_sync.model_facts import SyncSettings
from config.settings import MonitoringSettings
from identity.token_policy import Policy, describe
from observability import monitoring, telemetry
from sqlalchemy import event, func, select, text
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import (
    AUTH,
    CHAT,
    DATA,
    DIRECT,
    PREVIEW,
    SCHEMA,
    make,
    provider,
)
from test_routing import seed, update_alias


@asynccontextmanager
async def observe(app, engine, mode):
    """Benchmark real OTLP serialization with an isolated loopback sink."""
    assert mode in ("local", "collector", "outage")
    exported = 0

    async def receive(reader, writer):
        nonlocal exported
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            length = next(
                int(line.split(b":")[1])
                for line in headers.lower().splitlines()
                if line.startswith(b"content-length:")
            )
            data = json.loads(await reader.readexactly(length))
            spans = data["resourceSpans"][0]["scopeSpans"][0]["spans"]
            exported += sum(s["name"] == "ai_gateway.request" for s in spans)
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(receive, "127.0.0.1", 0)
    endpoint = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/traces"
    if mode != "collector":
        server.close()
        await server.wait_closed()
    try:
        observer = telemetry.Observer(
            engine,
            MonitoringSettings(
                metrics_token="x" * 32 if mode != "local" else "",
                otel_exporter_otlp_traces_endpoint=endpoint if mode != "local" else "",
                otel_traces_sampler_arg=1,
            ),
        )
        app.add_middleware(console.RequestLog, observer=observer)
        async with observer.lifespan(app):
            yield
        dropped = (
            observer.signals.registry.get_sample_value(
                "ai_gateway_telemetry_dropped_total", {"sink": "otlp"}
            )
            or 0
        )
        assert (exported > 0) == (mode == "collector")
        assert (dropped > 0) == (mode == "outage")
        print(
            json.dumps(
                {
                    "case": "telemetry",
                    "mode": mode,
                    "exported": exported,
                    "dropped": dropped,
                }
            )
        )
    finally:
        server.close()
        await server.wait_closed()


async def test_profile(storage, monkeypatch):
    count = int(os.getenv("PROFILE_REQUESTS", "100"))
    soak = int(os.getenv("PROFILE_SOAK", "0"))
    assert 1 <= count <= 1000 and 0 <= soak <= 5000
    public = bool(int(os.getenv("PROFILE_PUBLIC", "0")))
    mode = os.getenv("PROFILE_TELEMETRY", "local")
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": "m"}, {"connection": "b", "model": "n"}],
        output_schema=SCHEMA,
    )
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        raw = json.loads(json.dumps(row.config))
        raw["projects"]["app"].update(requests_per_minute=10000, concurrency=8)
        if public:
            for p in raw["providers"].values():
                p.update(provider_id="openai", base_url="https://api.openai.com/v1")
        row.config = raw
        # A large unrelated shared feed should have little impact on a small alias.
        s.add(
            db.PublicFeed(
                key=public_models.SOURCE,
                checked=int(time.time()),
                data={
                    public_models.INDEX: {
                        "origin": SyncSettings().model_catalog_url,
                        "sources": {},
                    },
                    **{
                        f"other/{i}": {"context": 8192, "padding": "x" * 160}
                        for i in range(20000)
                    },
                },
            )
        )
    queries = Counter()
    database_times = []
    lock_queries = []
    calls = Counter()
    seen = []
    send = provider(seen)

    def upstream(request):
        calls[request.method] += 1
        seen.clear()
        return send(request)

    @event.listens_for(storage.sync_engine, "before_cursor_execute")
    def statements(conn, cursor, statement, parameters, context, executemany):
        queries[statement.split(" ", 1)[0]] += 1
        context.started_at = time.perf_counter()

    @event.listens_for(storage.sync_engine, "after_cursor_execute")
    def duration(conn, cursor, statement, parameters, context, executemany):
        if tracing:
            duration_ms = (time.perf_counter() - context.started_at) * 1000
            database_times.append(duration_ms)
            # Includes time spent executing and fetching the locking query.
            if (
                ("FOR UPDATE" in statement and "workspace" in statement)
                or "lock_settlement(" in statement
                or "settle_request(" in statement
                or (
                    "register_request(" in statement
                    and parameters.get("started") is None
                )
            ):
                lock_queries.append(duration_ms)

    tracing = True

    app = make(storage, upstream)
    async with (
        observe(app, storage, mode),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers=AUTH,
        ) as client,
    ):

        async def one(path, data):
            start = time.perf_counter()
            result = await client.post(path, json=data)
            elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
            assert result.status_code == 200, result.text
            if path == PREVIEW:
                assert (
                    result.json()["valid"] and not result.json()["inference_performed"]
                )
            else:
                assert result.json()["usage"]["total_tokens"] == 10
            return elapsed_ms

        for name, path, body, concurrency in [
            ("preflight", PREVIEW, DATA, 1),
            ("direct", CHAT, DIRECT, 1),
            ("validated", CHAT, DATA, 1),
            ("validated", CHAT, DATA, 4),
        ]:
            cold = await one(path, body)
            for _ in range(5):
                await one(path, body)
            times = []
            database_times.clear()
            lock_queries.clear()
            queries.clear()
            calls.clear()
            start = time.perf_counter()
            for offset in range(0, count, concurrency):
                times.extend(
                    await asyncio.gather(
                        *(
                            one(path, body)
                            for _ in range(min(count - offset, concurrency))
                        )
                    )
                )
            elapsed = time.perf_counter() - start
            times.sort()
            assert calls["POST"] == (0 if path == PREVIEW else count)
            print(
                json.dumps(
                    {
                        "case": name,
                        "mode": mode,
                        "public": public,
                        "requests": count,
                        "concurrency": concurrency,
                        "first_ms": cold,
                        **{
                            f"p{p}_ms": times[math.ceil(p * count / 100) - 1]
                            for p in (50, 95, 99)
                        },
                        "requests_per_second": round(count / elapsed, 2),
                        "sql_per_request": round(queries.total() / count, 2),
                        "sql_ms_per_request": round(sum(database_times) / count, 3),
                        "locking_sql_ms_per_request": round(
                            sum(lock_queries) / count, 3
                        ),
                        "statements": dict(queries),
                        "upstream": dict(calls),
                    }
                ),
                flush=True,
            )

        if soak:
            tracing = False
            calls.clear()
            tracemalloc.start()
            try:
                for index in range(soak + 1):
                    if index % max(soak // 4, 1) == 0 or index == soak:
                        gc.collect()
                        live, peak = tracemalloc.get_traced_memory()
                        print(
                            json.dumps(
                                {
                                    "case": "soak",
                                    "requests": index,
                                    "live_bytes": live,
                                    "peak_bytes": peak,
                                }
                            ),
                            flush=True,
                        )
                    if index < soak:
                        await one(CHAT, DATA)
                assert calls["POST"] == soak
            finally:
                tracemalloc.stop()

    # Include the first and five warm-up requests for each generation case.
    expected = 3 * (count + 6) + soak
    async with AsyncSession(storage) as s:
        usage = describe(await s.get(db.ApiToken, db.digest("air_test")))
        assert usage["requests"] == expected and usage["used"] == expected * 10
        assert not usage["unreported"]
        assert (
            await s.scalar(select(func.count()).select_from(db.RequestLog)) == expected
        )
        assert (
            await s.scalar(
                select(func.count())
                .select_from(db.RequestLog)
                .where(db.RequestLog.delivery.is_not(None))
            )
            == expected
        )
        assert not await s.scalar(
            select(func.count())
            .select_from(db.AdmissionLease)
            .where(db.AdmissionLease.expires > 0)
        )
    print(
        json.dumps(
            {
                "case": "settlement",
                "admitted": expected,
                "tokens": usage["used"],
                "active_leases": 0,
            }
        ),
        flush=True,
    )
    # Check the cross-alias ordering independently of the alias index.
    async with storage.begin() as conn:
        await conn.execute(text("ANALYZE requestlog"))
        listing = monitoring.page_query("local", monitoring.QueryFields(), time.time())
        sql = listing.compile(
            dialect=storage.dialect, compile_kwargs={"literal_binds": True}
        )
        plan = (
            await conn.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + str(sql))
        ).scalar_one()[0]

        def indexes(node):
            if "Index Name" in node:
                yield node["Index Name"]
            for child in node.get("Plans", []):
                yield from indexes(child)

        print(
            json.dumps(
                {
                    "case": "request_list",
                    "rows": plan["Plan"]["Actual Rows"],
                    "indexes": list(indexes(plan["Plan"])),
                    "elapsed_ms": plan["Execution Time"],
                }
            ),
            flush=True,
        )
