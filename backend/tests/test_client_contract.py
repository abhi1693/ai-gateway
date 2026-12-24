"""Public discovery, SDK, adapter and replay contract tests on synthetic data."""

import asyncio
import json

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from openai import AsyncOpenAI, InternalServerError
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import (
    AUTH,
    CHAT,
    DATA,
    PREVIEW,
    SCHEMA,
    TRACE,
    VALID,
    make,
    provider,
    seed,
    update_alias,
)
from test_reliability import SINGLE, TRACES, activity


async def test_default_sdk_does_not_repeat_a_rejected_generation(storage):
    await seed(storage, Policy())
    await update_alias(storage, output_schema=SCHEMA, max_attempts=1)
    calls = []
    api = make(storage, provider(calls, "private rejected answer"))
    async with AsyncOpenAI(
        api_key="air_test",
        base_url="https://test/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api)),
    ) as client:
        with pytest.raises(InternalServerError) as exc:
            await client.chat.completions.create(**DATA)
    assert len(calls) == 1
    assert exc.value.code == "output_validation_failed"
    assert "private rejected answer" not in str(exc.value)
    assert exc.value.response.headers["x-should-retry"] == "false"
    assert (await activity(storage))["used"] == 10


@pytest.mark.parametrize(
    "status,body",
    [
        (200, {"choices": [{"message": {"tool_calls": [{"id": "private"}]}}]}),
        (200, {"choices": []}),
        (200, {"choices": [{"message": {"content": 42}}]}),
        (
            200,
            {
                "choices": [{"message": {"content": "private"}}],
                "error": {"message": "private"},
            },
        ),
        (500, {"error": {"message": "private"}}),
    ],
)
async def test_unusable_response_keeps_valid_usage_private(storage, status, body):
    await seed(storage, Policy(budget=100))
    calls = []
    raw = {
        **body,
        "usage": {
            "prompt_tokens": 7,
            "completion_tokens": 5,
            "private-data": "private",
        },
    }
    with TestClient(
        make(storage, provider(calls, httpx.Response(status, json=raw)))
    ) as c:
        result = c.post(CHAT, headers=TRACE, json=SINGLE)
        assert result.status_code == 502
        assert "private" not in result.text
        assert result.json()["routing"]["total_tokens"] == 12
        row = c.get(TRACES, headers=AUTH).json()["data"][0]
        assert row["outcome"] == "failed"
        assert row["total_tokens"] == 12
        assert (await activity(storage))["used"] == 12
        assert (await activity(storage))["unreported"] == 0
        assert len(calls) == 1


@pytest.mark.parametrize(
    "contents",
    [
        [{"choices": [{"delta": {"content": "part"}}]}],
        [{"choices": [], "usage": {"total_tokens": 4}}],
        [
            {"choices": [{"delta": {"content": "part"}, "finish_reason": "stop"}]},
            {"error": {"message": "private"}},
        ],
    ],
)
async def test_incomplete_stream_is_an_in_band_failure(storage, contents):
    await seed(storage, Policy())
    encoded = "".join(f"data: {json.dumps(event)}\r\n\r\n" for event in contents)
    stream = httpx.Response(
        200,
        content=encoded + "data: [DONE]\n\n",
        headers={"content-type": "text/event-stream"},
    )
    with TestClient(make(storage, provider([], stream))) as c:
        result = c.post(CHAT, headers=AUTH, json={**SINGLE, "stream": True})
        assert result.status_code == 200
        assert "private" not in result.text
        assert "[DONE]" not in result.text
        last = json.loads(result.text.strip().splitlines()[-1][6:])
        assert last["error"]["code"] == "upstream_error"
        row = c.get(TRACES, headers=AUTH).json()["data"][0]
        assert row["outcome"] == "failed"
        assert row["status"] == 502


def test_distinct_json_constraints_and_saved_validator_lifetime():
    from config.settings import Alias
    from inference import policies

    raw = {
        "targets": [{"connection": "a", "model": "m"}],
        "output_schema": {"const": True},
    }
    alias = Alias(**raw)
    validators = policies.enforcement(alias, DATA, {"const": 1})
    assert len(validators) == 2
    assert not all(v.is_valid(True) for v in validators)
    assert not all(v.is_valid(1) for v in validators)
    assert validators[0] is alias.output_validator
    assert alias.model_copy().output_validator is validators[0]
    assert Alias(**raw).output_validator is not validators[0]
    assert alias == Alias(**raw)


async def test_alias_options_permit_only_efforts_accepted_by_preflight(storage):
    await seed(storage, Policy(aliases=["test"]))
    calls = []
    await update_alias(
        storage,
        strategy="direct",
        targets=[{"connection": "a", "model": "m"}],
        reasoning_effort="low",
    )
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:

        def options():
            reply = client.options(CHAT, params={"model": "test"})
            assert reply.status_code == 200, reply.text
            return reply.json()

        contract = options()
        assert contract["common_reasoning_efforts"] == ["low"]
        assert contract["variants"][0]["reasoning_efforts"] == ["low"]
        rejected = {**DATA, "reasoning_effort": "high"}
        assert (
            client.post(PREVIEW, json=rejected).json()["error"]
            == "alias_effort_conflict"
        )
        assert (
            client.post(CHAT, json=rejected).json()["error"]["code"]
            == "alias_effort_conflict"
        )
        assert not calls
        assert client.post(CHAT, json=DATA).is_success
        assert calls[0]["reasoning_effort"] == "low"
        await update_alias(
            storage,
            reasoning_effort=None,
            targets=[{"connection": "a", "model": "m", "reasoning_effort": "high"}],
        )
        assert options()["common_reasoning_efforts"] == ["high"]
        assert client.post(CHAT, json=DATA).is_success
        assert calls[-1]["reasoning_effort"] == "high"


@pytest.mark.parametrize(
    "issue,expected",
    [
        ("catalog", "model_catalog_unavailable"),
        ("quota", "quota_unavailable"),
        ("effort", "unsupported_reasoning_effort"),
    ],
)
async def test_named_failure_reason_matches_preflight(storage, issue, expected):
    import time

    await seed(storage, Policy())
    await update_alias(
        storage, strategy="direct", targets=[{"connection": "a", "model": "m"}]
    )
    if issue == "quota":
        now = int(time.time())
        async with AsyncSession(storage) as s, s.begin():
            for n in ("a", "b"):
                s.add(
                    db.ConnectionUsage(
                        owner="local",
                        name=n,
                        activity={
                            "quota": {
                                "checked_at": now,
                                "windows": [{"remaining": 0, "resets_at": now + 120}],
                            }
                        },
                    )
                )
    calls = []

    def unavailable(request):
        assert request.method == "GET"
        return httpx.Response(503, text="private")

    data = {**DATA, **({"reasoning_effort": "none"} if issue == "effort" else {})}
    with TestClient(
        make(storage, unavailable if issue == "catalog" else provider(calls)),
        headers=AUTH,
    ) as c:
        preview = c.post(PREVIEW, json=data)
        assert preview.is_success
        assert preview.json()["error"] == expected
        assert not preview.json()["valid"]
        res = c.post(CHAT, json=data)
        assert res.status_code == {"catalog": 503, "quota": 429, "effort": 400}[issue]
        assert res.json()["error"]["code"] == expected
        assert res.headers["x-should-retry"] == "false"
        assert not calls
        assert (await activity(storage))["requests"] == 0


async def test_fixed_shape_conformance_and_unknown_usage(storage):
    await seed(storage, Policy())
    calls = []
    no_usage = httpx.Response(
        200,
        json={
            "routing": {"private": "secret"},
            "model": "m",
            "choices": [
                {
                    "message": {"content": "hello", "private": "secret"},
                    "finish_reason": "stop",
                }
            ],
        },
    )
    with TestClient(make(storage, provider(calls, no_usage)), headers=TRACE) as c:
        res = c.post(CHAT, json=SINGLE)
        body = res.json()
        assert "secret" not in res.text
        assert body["object"] == "chat.completion"
        assert body["model"] == "m"
        assert body["id"]
        assert body["choices"] == [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "hello"},
                "finish_reason": "stop",
            }
        ]
        assert "usage" not in body
        assert body["routing"]["total_tokens"] is None
        assert (await activity(storage))["unreported"] == 1


async def test_sdk_models_typed_answer_and_usage_stream(storage):
    """Use the actual SDK encoders, response validators and SSE reader."""
    from pydantic import BaseModel

    class Answer(BaseModel):
        locale: str
        credit: int | None

    await seed(storage, Policy())
    calls = []
    frames = [
        {"choices": [{"delta": {"role": "assistant", "content": "hello"}}]},
        {"choices": [{"delta": {"content": " world"}, "finish_reason": "stop"}]},
        {
            "choices": [],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        },
    ]
    stream = httpx.Response(
        200,
        content="".join(f"data: {json.dumps(event)}\n\n" for event in frames)
        + "data: [DONE]\n\n",
        headers={"content-type": "text/event-stream"},
    )
    api = make(storage, provider(calls, VALID, stream))
    async with AsyncOpenAI(
        api_key="air_test",
        base_url="https://test/v1",
        http_client=httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api)),
    ) as client:
        models = {item.id async for item in client.models.list()}
        assert {"test", "a/m"} <= models
        pinned = {
            item.id
            async for item in client.models.list(extra_headers={"X-AI-Provider": "a"})
        }
        assert "a/m" in pinned
        assert "test" not in pinned
        assert not calls
        answer = await client.chat.completions.parse(
            **DATA, response_format=Answer, extra_headers={"X-AI-Trace": "true"}
        )
        assert answer.choices[0].message.parsed == Answer(locale="en-us", credit=None)
        assert answer.usage.total_tokens == answer.routing["total_tokens"] == 10
        assert len(answer.routing["attempts"]) == 1
        result = await client.chat.completions.create(
            **SINGLE, stream=True, stream_options={"include_usage": True}
        )
        chunks = [item async for item in result]
        assert len({chunk.id for chunk in chunks}) == 1
        assert (
            "".join(c.choices[0].delta.content for c in chunks if c.choices)
            == "hello world"
        )
        assert chunks[-2].choices[0].finish_reason == "stop"
        assert chunks[-1].usage.total_tokens == 5
    assert len(calls) == 2
    assert (await activity(storage))["used"] == 15


async def test_replay_preflight_then_direct_vs_validated_escalation(storage):
    from test_benchmark import benchmark

    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
        max_attempts=2,
        output_schema=SCHEMA,
    )
    calls = []
    bad = '{"locale":"private_rejected_answer","credit":null}'
    suite = benchmark["Suite"].model_validate(
        {
            "arms": {
                "fixed": {"model": SINGLE["model"]},
                "validated": {"model": DATA["model"]},
            },
            "cases": [
                {
                    "id": "extract",
                    "request": {
                        "messages": DATA["messages"],
                        "validation_schema": SCHEMA,
                    },
                    "expected_json": json.loads(VALID),
                }
            ],
        }
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=make(storage, provider(calls, VALID, bad, VALID))
        ),
        base_url="http://test",
        headers=AUTH,
    ) as c:
        for arm in suite.arms.values():
            plan = await benchmark["trial"](c, arm, suite.cases[0], preflight=True)
            assert plan["valid"], plan
        assert not calls
        assert (await c.get(TRACES)).json()["data"] == []
        report = await benchmark["replay"](c, suite, 1)
        assert [d["model"] for d in calls] == ["m", "m", "n"], report
        assert (
            "private_rejected_answer"
            not in json.dumps(report) + (await c.get(TRACES)).text
        )
        fixed, routed = report["summary"].values()
        assert fixed["accepted"] == routed["accepted"] == 1
        assert fixed["tokens_per_accepted"] == 10
        assert fixed["retries"] == 0
        assert routed["tokens_per_accepted"] == 20
        assert routed["retries"] == 1
        assert (await activity(storage))["used"] == 30


async def test_versioned_http_errors_do_not_echo_paths_or_enable_retry(storage):
    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as c:
        for response, status, code in [
            (c.put(CHAT), 405, "method_not_allowed"),
            (c.post("/v1/secret-workload"), 404, "endpoint_not_found"),
        ]:
            assert response.status_code == status
            assert (
                response.json()["error"]["type"]
                == response.json()["error"]["code"]
                == code
            )
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-should-retry"] == "false"
            assert "secret-workload" not in response.text
            if status == 405:
                assert "POST" in response.headers["allow"]
        assert not calls


async def test_documented_v1_client_round_trip(storage, monkeypatch, tmp_path):
    """Exercise the published snippet with both HTTP clients over loopback."""
    import runpy
    import socket
    from pathlib import Path

    import uvicorn
    from openai import ConflictError

    code = (
        (Path(__file__).resolve().parents[2] / "docs/api-v1.md")
        .read_text()
        .split("## An example client", 1)[1]
        .split("```python\n", 1)[1]
        .split("```", 1)[0]
    )
    sample = tmp_path / "client.py"
    sample.write_text(code)
    example = runpy.run_path(str(sample))
    await seed(storage, Policy())
    calls = []
    application = make(storage, provider(calls, '{"label":"ok"}'))
    server = uvicorn.Server(
        uvicorn.Config(application, ws="none", access_log=False, log_level="error")
    )
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("API_TOKEN", "air_test")
    monkeypatch.setenv("AI_ALIAS", DATA["model"])

    def submit():
        return example["classify"](
            "job-1",
            "synthetic",
            lambda text, answer: text == "synthetic" and answer.label == "ok",
        )

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        monkeypatch.setenv(
            "AI_BASE_URL", f"http://127.0.0.1:{sock.getsockname()[1]}/v1"
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        task.result()
                        pytest.fail("Loopback server exited before startup")
                    await asyncio.sleep(0.01)
                trace_id, model, result, accepted = await submit()
                assert len(trace_id) == 32
                assert model == "test"
                assert result.label == "ok"
                assert accepted
                with pytest.raises(ConflictError) as err:
                    await submit()
                assert err.value.code == "duplicate_request"
                assert len(calls) == 1
                assert (await activity(storage))["used"] == 10
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


@pytest.mark.parametrize(
    ("sse", "stream"), [(False, False), (True, False), (True, True)]
)
async def test_responses_adapter_measures_original_chat_schema(
    storage, monkeypatch, sse, stream
):
    from providers import GROK_PROXY

    await seed(storage, Policy())
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        row.config = {
            **row.config,
            "providers": {
                n: {"oauth": "xai", "base_url": GROK_PROXY} for n in ("a", "b")
            },
        }
    monkeypatch.setattr("inference.service.credential", lambda *args: "synthetic")

    def upstream(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "m", "api_backend": "responses"}]}
            )
        assert request.url.path == "/v1/responses"
        assert json.loads(request.content)["text"]["format"]["schema"] == SCHEMA
        result = {
            "status": "completed",
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": VALID}]}
            ],
            "usage": {"input_tokens": 7, "output_tokens": 3},
        }
        if sse:
            return httpx.Response(
                200,
                content="data: "
                + json.dumps({"type": "response.completed", "response": result})
                + "\n\n",
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(200, json=result)

    request = {
        **SINGLE,
        "stream": stream,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": SCHEMA},
        },
    }
    with TestClient(make(storage, upstream), headers=TRACE) as c:
        reply = c.post(CHAT, json=request)
        assert reply.is_success, reply.text
        history = c.get(TRACES).json()["data"][0]
        for row in [history] if stream else [history, reply.json()["routing"]]:
            assert row["total_tokens"] == 10
            attempt = row["attempts"][0]
            assert attempt["structured"], attempt
            assert attempt["schema_valid"] is True, attempt


async def test_streamed_usage_combines_cumulative_aliases(storage):
    await seed(storage, Policy())
    events = [
        {
            "choices": [{"delta": {"content": "ok"}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 1},
        },
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"input_tokens": 7, "output_tokens": 3}},
    ]
    response = httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content="".join(f"data: {json.dumps(ev)}\n\n" for ev in events)
        + "data: [DONE]\n\n",
    )
    with TestClient(make(storage, provider([], response)), headers=AUTH) as c:
        reply = c.post(
            CHAT,
            json={**SINGLE, "stream": True, "stream_options": {"include_usage": True}},
        )
        assert reply.text.endswith("data: [DONE]\n\n")
        final = json.loads(reply.text.strip().splitlines()[-3][6:])
        assert final["usage"] == {
            "prompt_tokens": 7,
            "completion_tokens": 3,
            "total_tokens": 10,
        }
        assert (await activity(storage))["used"] == 10
