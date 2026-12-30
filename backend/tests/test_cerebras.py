import asyncio
import json

import httpx
import pytest
from config.settings import Settings
from fastapi.testclient import TestClient
from providers.registry import builtin
from test_completions import AUTH, CHAT, DATA, OTHER, gateway

URL = "https://api.cerebras.ai/v1"
GPT = "gpt-oss-120b"
QWEN = "qwen-3.8-27b"
PRIVATE = "project/fast-v2"
TOOL = {
    "type": "function",
    "function": {"name": "weather", "parameters": {"type": "object", "properties": {}}},
}
USAGE = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}


def client_for(handle):
    async def send(request):
        assert str(request.url).startswith(URL + "/")
        key = request.headers["authorization"]
        assert key in ("Bearer key-one", "Bearer key-two")
        if request.method == "GET":
            assert request.url.path == "/v1/models"
            ids = [GPT, QWEN] if key.endswith("one") else [PRIVATE]
            return httpx.Response(200, json={"data": [{"id": i} for i in ids]})
        assert request.url.path == CHAT
        body = json.loads(request.content)
        assert (key == "Bearer key-two") == (body["model"] == PRIVATE)
        result = handle(body)
        return await result if asyncio.iscoroutine(result) else result

    cfg = Settings(
        providers={
            n: {
                "base_url": URL,
                "provider_id": "cerebras",
                "token_field": "max_completion_tokens",
            }
            for n in ("first", "second")
        },
        projects={
            "one": {"providers": ["first", "second"], "max_tokens": 65536},
            "two": {"providers": ["first"]},
        },
    )
    return TestClient(
        gateway(
            cfg,
            {AUTH["Authorization"]: "one", OTHER["Authorization"]: "two"},
            transport=httpx.MockTransport(send),
            keys={"first": "key-one", "second": "key-two"},
        )
    )


def reply():
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {"role": "assistant", "content": "answer"},
                    "finish_reason": "stop",
                }
            ],
            "usage": USAGE,
        },
    )


def test_cerebras_accounts():
    adapter = builtin("cerebras")
    assert adapter.url == URL
    assert adapter.connection_choice(oauth_clients=set(), configured=False).methods == [
        "api_key"
    ]
    calls = []
    with client_for(lambda b: calls.append(b) or reply()) as client:
        for name in ("first/" + GPT, "second/" + PRIVATE):
            result = client.post(
                CHAT, headers=AUTH, json={**DATA, "model": name, "max_tokens": 24}
            )
            assert result.status_code == 200, result.text
            assert result.json()["usage"] == USAGE
        for name in ("first/" + PRIVATE, "second/" + GPT):
            assert (
                client.post(
                    CHAT, headers=AUTH, json={**DATA, "model": name}
                ).status_code
                >= 400
            )
        assert PRIVATE not in client.get("/v1/models", headers=OTHER).text
    assert [b["model"] for b in calls] == [GPT, PRIVATE]
    assert all(
        b["max_completion_tokens"] == 24 and "max_tokens" not in b for b in calls
    )


@pytest.mark.parametrize(
    ("target", "options"),
    [
        ("first/" + GPT, {"reasoning_effort": "none"}),
        ("first/" + GPT, {"max_completion_tokens": 40961}),
        (
            "first/" + GPT,
            {
                "max_tokens": 100,
                "tools": [TOOL],
                "response_format": {"type": "json_object"},
            },
        ),
        ("first/" + GPT, {"service_tier": "priority"}),
        (
            "first/" + GPT,
            {"max_tokens": 32, "tools": [TOOL], "parallel_tool_calls": "yes"},
        ),
        ("first/" + GPT, {"max_tokens": 32, "tools": [TOOL], "tool_choice": "bad"}),
        (
            "first/" + GPT,
            {
                "max_tokens": 32,
                "tools": [TOOL],
                "tool_choice": {"type": "function", "function": {"name": "other"}},
            },
        ),
        ("first/" + GPT, {"top_k": 5}),
        ("second/" + PRIVATE, {"reasoning_effort": "high"}),
        ("second/" + PRIVATE, {"tools": [TOOL]}),
        ("second/" + PRIVATE, {"response_format": {"type": "json_object"}}),
    ],
)
def test_cerebras_rejects_before_dispatch(target, options):
    with client_for(lambda b: pytest.fail("unexpected dispatch")) as client:
        result = client.post(
            CHAT, headers=AUTH, json={**DATA, "model": target, **options}
        )
        assert result.status_code == 400, result.text


def test_cerebras_tool_and_structured_output():
    call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "weather", "arguments": "{}"},
    }

    def handle(body):
        if "tools" in body:
            assert body["tools"] == [TOOL]
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [call],
                            },
                        }
                    ]
                },
            )
        assert body["reasoning_effort"] == "none"
        assert body["response_format"] == {"type": "json_object"}
        return reply()

    with client_for(handle) as client:
        result = client.post(
            CHAT,
            headers=AUTH,
            json={**DATA, "model": "first/" + GPT, "max_tokens": 100, "tools": [TOOL]},
        )
        assert result.status_code == 200, result.text
        assert result.json()["choices"][0]["message"]["tool_calls"] == [call]
        result = client.post(
            CHAT,
            headers=AUTH,
            json={
                **DATA,
                "model": "first/" + QWEN,
                "max_tokens": 100,
                "reasoning_effort": "none",
                "response_format": {"type": "json_object"},
            },
        )
        assert result.status_code == 200, result.text


@pytest.mark.parametrize(
    "option",
    [
        {"top_p": 1.1},
        {"temperature": -1},
        {"frequency_penalty": 3},
        {"presence_penalty": -3},
        {"stop": ["a"] * 5},
    ],
)
def test_cerebras_sampling_ranges(option):
    calls = []
    with client_for(lambda b: calls.append(b) or reply()) as client:
        result = client.post(
            CHAT,
            headers=AUTH,
            json={**DATA, "model": "first/" + GPT, "max_tokens": 42, **option},
        )
        assert result.status_code == 400
        assert not calls


@pytest.mark.parametrize("include", [True, False])
def test_cerebras_final_usage(include):
    from test_failover import frames

    calls = []

    def send(body):
        calls.append(body)
        return frames(
            {"choices": [{"delta": {"content": "hello"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": USAGE},
            "[DONE]",
        )

    with client_for(send) as client:
        options = {"stream_options": {"include_usage": True}} if include else {}
        result = client.post(
            CHAT,
            headers=AUTH,
            json={
                **DATA,
                "model": "first/" + GPT,
                "max_tokens": 100,
                "stream": True,
                **options,
            },
        )
        assert result.status_code == 200, result.text
        assert "hello" in result.text and result.text.count("[DONE]") == 1
        assert result.text.count('"total_tokens"') == int(include)
        assert "stream_options" not in calls[0]


async def test_cerebras_refresh():
    from config.settings import Provider

    import catalog

    ids = [PRIVATE, GPT]
    cfg = Provider(base_url=URL, provider_id="cerebras")

    def send(req):
        assert req.headers["authorization"] == "Bearer scoped-key"
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    caps = {}
    models = catalog.OperationCatalog(
        cfg,
        httpx.MockTransport(send),
        catalog.connection(cfg, "scoped-key"),
        caps,
        None,
        5,
    )
    assert set(await models.refresh()) == {PRIVATE, GPT}
    ids.remove(PRIVATE)
    assert set(await models.refresh()) == {GPT}
    assert PRIVATE not in caps


@pytest.mark.parametrize("status", [401, 403, 429, 503, "timeout"])
def test_cerebras_provider_errors(status):
    def send(body):
        if status == "timeout":
            raise httpx.ReadTimeout("private-message")
        return httpx.Response(status, json={"error": {"message": "private-message"}})

    with client_for(send) as client:
        result = client.post(
            CHAT, headers=AUTH, json={**DATA, "model": "first/" + GPT, "max_tokens": 42}
        )
        assert result.status_code >= 400
        assert "private-message" not in result.text


async def setup_route(storage, **options):
    from storage import database as db
    from test_aliases import A, B, setup

    await setup(
        storage, {"test": {"strategy": "failover", "targets": [A, B], **options}}
    )
    async with db.AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.config = {
            **ws.config,
            "providers": {
                **ws.config["providers"],
                "a": {
                    "provider_id": "cerebras",
                    "base_url": URL,
                    "token_field": "max_completion_tokens",
                },
            },
        }
        db.configuration(ws)


@pytest.mark.parametrize("partial", [False, True])
async def test_cerebras_alias_fallback(storage, partial):
    from observability import monitoring
    from test_alias_execution import DATA as routed
    from test_alias_execution import TRACE
    from test_failover import frames
    from test_monitoring import observed

    await setup_route(storage)
    hosts = []

    async def send(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        hosts.append(req.url.host)
        if req.url.host == "api.cerebras.ai":
            if partial:
                return frames(
                    {"choices": [{"delta": {"content": "First"}}]},
                    {"error": {"status": 503}},
                )
            await asyncio.sleep(0.03)
            return httpx.Response(429, json={"error": {"message": "Rate limit"}})
        return frames(
            {"choices": [{"delta": {"content": "Recovered"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": USAGE},
            "[DONE]",
        )

    _, session = observed(storage, send)
    with session as client:
        result = client.post(CHAT, headers=TRACE, json={**routed, "stream": True})
        assert result.headers["x-ai-trace-id"]
        if partial:
            assert "First" in result.text and "[DONE]" not in result.text
            assert hosts == ["api.cerebras.ai"]
            return
        assert result.status_code == 200, result.text
        assert hosts == ["api.cerebras.ai", "b.example"]
        assert "Recovered" in result.text
    detail = await monitoring.details(storage, "local", result.headers["x-ai-trace-id"])
    first, last = detail.calls
    assert first.provider_status == 429 and last.success
    assert detail.job.outcome == "completed" and detail.job.attempts == 2
    assert detail.job.tokens == 10
    assert last.first_token_ms is not None
    assert last.first_token_ms <= last.duration_ms
    assert last.start_ms >= 30


async def test_cerebras_deadline_cancels_provider(storage):
    from test_alias_execution import DATA as routed
    from test_alias_execution import TRACE, make

    await setup_route(storage, deadline_ms=2000)
    cancelled = asyncio.Event()

    async def send(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        assert request.url.host == "api.cerebras.ai"
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        pytest.fail("The provider request outlived the alias deadline")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, send)), base_url="https://local"
    ) as client:
        result = await client.post(CHAT, headers=TRACE, json=routed)
    assert result.status_code == 504
    assert cancelled.is_set()


def test_cerebras_prices_apply_only_to_reviewed_ids():
    from pathlib import Path

    from model_registry.sources import read_catalog
    from model_registry.store import hints

    _, items = read_catalog(Path(__file__).resolve().parents[2] / "catalog")
    rates = {row.upstream_id: hints(row) for row in items if row.provider == "cerebras"}
    assert PRIVATE not in rates
    for model, price_in, price_out in ((GPT, 0.35, 0.75), (QWEN, 0.99, 1.49)):
        assert rates[model]["input_usd"] == price_in
        assert rates[model]["output_usd"] == price_out
        assert rates[model]["structured_outputs"]


@pytest.mark.parametrize(
    "tools",
    [[{"type": "web_search"}], [{"type": "function", "function": {}}], [TOOL, TOOL]],
)
def test_cerebras_only_accepts_named_functions(tools):
    calls = []
    with client_for(lambda body: calls.append(body) or reply()) as client:
        result = client.post(
            CHAT,
            headers=AUTH,
            json={**DATA, "model": "first/" + GPT, "max_tokens": 128, "tools": tools},
        )
        assert result.status_code == 400
        assert not calls


def test_cerebras_streamed_function_call():
    from test_failover import frames

    def send(body):
        assert body["tool_choice"] == "auto"
        return frames(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "t1",
                                    "type": "function",
                                    "function": {"name": "weather", "arguments": "{}"},
                                }
                            ]
                        }
                    }
                ]
            },
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            "[DONE]",
        )

    with client_for(send) as client:
        result = client.post(
            CHAT,
            headers=AUTH,
            json={
                **DATA,
                "model": "first/" + QWEN,
                "max_tokens": 128,
                "tools": [TOOL],
                "tool_choice": "auto",
                "stream": True,
            },
        )
        assert result.status_code == 200
        assert "weather" in result.text and "[DONE]" in result.text
        assert '"usage"' not in result.text


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize(
    "model,expected", [(GPT, "0.00005110"), (QWEN, "0.00012244"), (PRIVATE, None)]
)
async def test_cerebras_settled_spend(storage, stream, model, expected):
    from decimal import Decimal

    from costs.models import CostCall, CostPeriod
    from costs.totals import CostFilters, report
    from observability import activity, monitoring
    from sqlalchemy import text
    from sqlmodel import select
    from storage import database as db
    from test_alias_execution import TRACE
    from test_costs import budget
    from test_failover import frames
    from test_monitoring import observed

    await setup_route(storage)
    async with db.AsyncSession(storage) as s, s.begin():
        # Exercise a fresh review even after the shipped rates age out.
        await (await s.connection()).execute(
            text(
                "UPDATE catalogoffering SET reviewed=current_date::text WHERE provider='cerebras'"
            )
        )
        s.add(budget(mode="track"))
    usage = {
        "prompt_tokens": 71,
        "completion_tokens": 35,
        "total_tokens": 106,
        "completion_tokens_details": {"reasoning_tokens": 20},
    }

    def send(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": model}]})
        assert req.url.host == "api.cerebras.ai"
        if stream:
            return frames(
                {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]},
                {"choices": [], "usage": usage},
                "[DONE]",
            )
        return httpx.Response(200, json={**reply().json(), "usage": usage})

    _, session = observed(storage, send)
    with session as client:
        result = client.post(
            CHAT,
            headers=TRACE,
            json={**DATA, "model": "a/" + model, "stream": stream, "max_tokens": 128},
        )
        assert result.status_code == 200, result.text
    detail = await monitoring.details(storage, "local", result.headers["x-ai-trace-id"])
    amount = Decimal(expected) if expected else None
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert row.provider == "cerebras"
        assert row.tokens == 106
        assert row.usd == amount, row.details
        assert row.state == ("estimated" if expected else "unknown")
        period = (await s.exec(select(CostPeriod))).one()
        assert period.spent == (amount or 0)
        assert period.unresolved == int(expected is None)
    assert detail.job.estimated_usd == (float(amount) if amount else None)
    summary = await report(storage, "owner", "local", CostFilters(group="provider"))
    assert summary.groups[0].id == "cerebras"
    assert Decimal(summary.current.known) == (amount or 0)
    assert summary.current.unresolved == int(expected is None)
    overview = await activity.report(storage, "owner", "local", "24h", "live")
    assert overview.current.tokens == 106
    assert overview.current.estimated_usd == detail.job.estimated_usd
    assert overview.model_totals[0].estimated_usd == detail.job.estimated_usd
