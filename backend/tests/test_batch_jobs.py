"""Offline OpenAI Batch tests using the real queue, router and ledger."""

import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from costs import ledger
from costs.models import CostCall
from identity.token_policy import Policy
from inference.service import Router
from jobs import openai_batch
from model_registry.schema import offering_id
from price_feeds import FEEDS
from sqlmodel import select
from storage import database as db
from storage import job_store
from test_alias_execution import DIRECT, TRACE
from test_price_feeds import NOW, dataset, feed, info, model
from test_routing import DATA, seed

BATCH = {"X-AI-Processing": "batch"}


@pytest.mark.parametrize(
    "payload,wrong", [(DIRECT, False), (DATA, False), (DIRECT, True)]
)
async def test_batch_job(storage, monkeypatch, payload, wrong):
    monkeypatch.setattr(openai_batch, "POLL_SECONDS", 0)
    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.config["aliases"]["test"]["strategy"] = "balanced"
        row.config = {
            **row.config,
            "providers": {
                **row.config["providers"],
                "a": {"provider_id": "openai", "base_url": "https://api.openai.com/v1"},
            },
        }
    calls = []
    line = {}

    def send(req):
        path = req.url.path
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        assert req.url.host == "api.openai.com"
        calls.append((req.method, path))
        if req.method == "DELETE":
            result = {"deleted": True}
        elif path == "/v1/files":
            line.update(
                next(
                    json.loads(line)
                    for line in req.content.splitlines()
                    if line.startswith(b"{")
                )
            )
            assert line["url"] == "/v1/chat/completions"
            assert line["body"]["model"] == "m"
            result = {"id": "file-in"}
        elif path == "/v1/batches":
            assert json.loads(req.content) == {
                "input_file_id": "file-in",
                "completion_window": "24h",
                "endpoint": "/v1/chat/completions",
                "output_expires_after": {"anchor": "created_at", "seconds": 90000},
            }
            result = {"id": "batch_1", "status": "validating"}
        elif path == "/v1/batches/batch_1":
            result = {
                "id": "batch_1",
                "status": "completed",
                "output_file_id": "file-out",
            }
        else:
            assert path == "/v1/files/file-out/content"
            if calls.count(("GET", path)) == 1:
                return httpx.Response(503)
            result = {
                "custom_id": "other" if wrong else line["custom_id"],
                "response": {
                    "status_code": 200,
                    "body": {
                        "model": "m",
                        "choices": [
                            {"message": {"content": "answer"}, "finish_reason": "stop"}
                        ],
                        "usage": {
                            "prompt_tokens": 7,
                            "completion_tokens": 3,
                            "total_tokens": 10,
                        },
                        "service_tier": "default",
                    },
                },
            }
        return httpx.Response(200, json=result)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router),
        base_url="http://test",
        headers={"Authorization": TRACE["Authorization"]},
    ) as c:
        assert (
            await c.post("/v1/jobs", headers=BATCH, json={**DIRECT, "model": "b/m"})
        ).status_code == 400
        assert (
            await c.post(
                "/v1/jobs", headers={"X-AI-Processing": "invalid"}, json=DIRECT
            )
        ).status_code == 400
        assert (
            await c.post("/v1/chat/completions", headers=BATCH, json=payload)
        ).status_code == 400
        key = {"Idempotency-Key": "batch-submission"}
        res = await c.post("/v1/jobs", headers={**BATCH, **key}, json=payload)
        assert (await c.post("/v1/jobs", headers=key, json=payload)).status_code == 409
        assert res.status_code == 202, res.text
        assert res.json()["processing"] == "batch"
        path = "/v1/jobs/" + res.json()["id"]
        assert await job_store.claim(storage, batch=False) is None
        state = await router.jobs.execute(await job_store.claim(storage, batch=True))
        view = (await c.get(path)).json()
        assert state == ("failed" if wrong else "succeeded"), (view, calls)
        assert calls.count(("POST", "/v1/batches")) == 1
        assert calls.count(("GET", "/v1/files/file-out/content")) == 2
        assert calls[-2:] == [
            ("DELETE", "/v1/files/file-in"),
            ("DELETE", "/v1/files/file-out"),
        ]
        async with db.AsyncSession(storage) as s:
            assert not (await s.exec(select(db.ModelMinute))).all()
            receipt = (await s.exec(select(CostCall))).one()
            assert receipt.details["options"]["tier"] == "batch"
        if wrong:
            assert view["error"]["code"] == "invalid_batch_response"
            return
        assert "answer" in (await c.get(path + "/result")).text
        duplicate_mode = await c.post(
            path + "/restart",
            headers=[("X-AI-Processing", "batch"), ("X-AI-Processing", "standard")],
        )
        assert duplicate_mode.status_code == 400
        assert duplicate_mode.json()["error"]["code"] == "invalid_job_processing"
        invalid = await c.post(
            path + "/continue", json={"content": "next", "model": "other"}
        )
        assert invalid.status_code == 400
        assert invalid.json()["error"]["code"] == "invalid_request"
        child = await c.post(path + "/continue", json={"content": "next"})
        assert child.json()["processing"] == "batch"
        assert (await c.post(path + "/restart")).json()["processing"] == "batch"
        standard = await c.post(
            path + "/restart", headers={"X-AI-Processing": "standard"}
        )
        assert standard.status_code == 202
        assert "processing" not in standard.json()

        # A missing retention deadline must never make a stored result permanent.
        async with db.AsyncSession(storage) as session, session.begin():
            job = await session.get(db.InferenceJob, res.json()["id"])
            job.expires = None
        assert (await c.get(path)).json()["status"] == "expired"
        assert (await c.get(path + "/result")).status_code == 410


def test_batch_rates():
    m = model(
        price_variants=[
            {
                "when": {"processing": "batch"},
                "prices": {"input_mtok": 1, "output_mtok": 5},
            }
        ]
    )
    feeds = {"genai-prices": feed(FEEDS["genai-prices"].parse(dataset(m)))}
    snapshot = info(feeds)
    broken = model(
        price_variants=[
            {"when": {"processing": "batch"}, "prices": {"unknown_mtok": 5}}
        ]
    )
    safe = info({"genai-prices": feed(FEEDS["genai-prices"].parse(dataset(broken)))})
    assert safe["values"]["input_usd"] == 2
    assert len(safe["public_prices"]["rates"]) == 2
    entry = SimpleNamespace(
        prices=[{"direction": "input", "usd": 8}],
        operation="chat",
        hints={"input_usd": 8},
        checked=NOW,
        model_id="id",
    )
    reviewed = info({**feeds, "registry": {offering_id("openai", False, "m"): entry}})
    native = info(feeds, native={"input_usd": 8, "output_usd": 7})
    for existing in (native, reviewed):
        assert existing["values"]["input_usd"] == 8
        assert len(existing["public_prices"]["rates"]) == 2
        assert all(r["tier"] == "batch" for r in existing["public_prices"]["rates"])
    batch = ledger.calculator(None, "m", snapshot, "chat", {}, "openai_batch", NOW)
    batch.provider = "openai"
    batch.capture({"service_tier": "default"})
    assert batch.options["tier"] == "batch"
    assert len(batch.rates) == 2
    assert all(r.get("tier") == "batch" for r in batch.rates)
    standard = ledger.calculator(None, "m", snapshot, "chat", {}, None, NOW)
    units = {"input": 100, "output": 10}
    assert batch.calculate(units).amount == Decimal("0.00015")
    assert standard.calculate(units).amount == Decimal("0.00030")
    assert len(standard.rates) == 2
    assert all(not r.get("tier") for r in standard.rates)
    assert not ledger.calculator(
        None, "m", {"public_prices": None}, "chat", {}, "openai_batch", NOW
    ).rates


@pytest.mark.parametrize("case", ["cancel", "expired", "rejected", "lost", "revoked"])
async def test_batch_failure_and_cleanup(case, monkeypatch):
    monkeypatch.setattr(openai_batch, "POLL_SECONDS", 0)
    meter = Mock(
        recheck=AsyncMock(return_value="invalid_api_key" if case == "revoked" else None)
    )
    calls = []
    polling = asyncio.Event()

    async def send(req):
        path = req.url.path
        calls.append(path)
        if path == "/v1/files":
            return httpx.Response(200, json={"id": "file-in"})
        if path == "/v1/batches":
            if case == "lost":
                raise httpx.ReadError("lost response")
            if case == "rejected":
                return httpx.Response(400)
            return httpx.Response(
                200,
                json={
                    "id": "batch_1",
                    "status": "expired" if case == "expired" else "in_progress",
                },
            )
        if path == "/v1/batches/batch_1":
            polling.set()
            await asyncio.Future()
        if path.endswith("/cancel"):
            return httpx.Response(200, json={"status": "cancelling"})
        assert req.method == "DELETE"
        return httpx.Response(200, json={"deleted": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        task = asyncio.create_task(openai_batch.generate(client, {}, meter, {}))
        if case == "cancel":
            await asyncio.wait_for(polling.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert calls[-1] == "/v1/batches/batch_1/cancel"
        elif case == "lost":
            with pytest.raises(httpx.ReadError):
                await task
            assert calls[-1] == "/v1/batches"
        else:
            with pytest.raises(
                openai_batch.BatchError,
                match="invalid_api_key" if case == "revoked" else "batch_" + case,
            ):
                await task
            assert calls[-1] == "/v1/files/file-in"
        assert calls.count("/v1/batches") == int(case != "revoked")
        assert meter.dispatch.call_count == int(case != "revoked")


@pytest.mark.parametrize(
    "upload,start,poll,exception,cleanup",
    [
        (["not an object"], None, None, openai_batch.BatchError, []),
        ({"id": "file-../bad"}, None, None, openai_batch.BatchError, []),
        ({"id": "file-in"}, 500, None, httpx.HTTPStatusError, []),
        (
            {"id": "file-in"},
            {"id": "batch_1", "status": "delayed"},
            None,
            openai_batch.BatchError,
            ["cancel", "delete"],
        ),
        (
            {"id": "file-in"},
            {"id": "batch_1", "status": "completed"},
            None,
            openai_batch.BatchError,
            ["delete"],
        ),
        (
            {"id": "file-in"},
            {"id": "batch_1", "status": "in_progress"},
            [404],
            httpx.HTTPStatusError,
            ["cancel", "delete"],
        ),
        (
            {"id": "file-in"},
            {"id": "batch_1", "status": "validating"},
            [
                429,
                "reset",
                503,
                {
                    "id": "batch_2",
                    "status": "completed",
                    "output_file_id": "file-other",
                },
            ],
            openai_batch.BatchError,
            ["cancel", "delete"],
        ),
    ],
)
async def test_batch_protocol_errors_never_replay_writes_or_follow_other_results(
    upload, start, poll, exception, cleanup, monkeypatch
):
    monkeypatch.setattr(openai_batch, "POLL_SECONDS", 0)
    replies = iter(poll or ())
    meter = Mock(recheck=AsyncMock(return_value=None))
    calls = []
    cleaned = []

    def respond(value):
        return (
            httpx.Response(value)
            if isinstance(value, int)
            else httpx.Response(200, json=value)
        )

    def send(request):
        key = request.method, request.url.path
        calls.append(key)
        match key:
            case ("POST", "/v1/files"):
                return respond(upload)
            case ("POST", "/v1/batches"):
                return respond(start)
            case ("GET", "/v1/batches/batch_1"):
                value = next(replies)
                if value == "reset":
                    raise httpx.ReadError("connection reset")
                return respond(value)
            case ("POST", "/v1/batches/batch_1/cancel"):
                cleaned.append("cancel")
                return respond({"status": "cancelled"})
            case ("DELETE", "/v1/files/file-in"):
                cleaned.append("delete")
                return respond({"deleted": True})
            case _:
                pytest.fail(f"unexpected request {key}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        with pytest.raises(exception):
            await openai_batch.generate(client, {}, meter, {})
    assert calls.count(("POST", "/v1/files")) == 1
    assert calls.count(("POST", "/v1/batches")) == int(start is not None)
    assert calls.count(("GET", "/v1/batches/batch_1")) == len(poll or ())
    assert cleaned == cleanup
