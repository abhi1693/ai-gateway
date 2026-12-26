import json
import runpy
import sys
from functools import partial
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = str(ROOT / "scripts/benchmark.py")
EXAMPLE = ROOT / "examples/benchmark.json"
benchmark = runpy.run_path(SCRIPT)


def test_cli_defaults_to_dry_run(monkeypatch, capsys):
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", [SCRIPT, str(EXAMPLE), "--repeats", "2"])
    runpy.run_path(SCRIPT, run_name="__main__")
    assert json.loads(capsys.readouterr().out) == {"planned_requests": 6, "sent": 0}


@pytest.mark.parametrize(
    "options,reason",
    [
        (["--repeats", "334"], "between 1 and 1000"),
        (["--preflight", "--run"], "separate single pass"),
        (["--run", "--base-url", "http://remote.example"], "HTTPS origin"),
        (["--run"], "Set API_TOKEN"),
    ],
)
def test_cli_rejects_invalid_run(monkeypatch, capsys, options, reason):
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", [SCRIPT, str(EXAMPLE), *options])
    with pytest.raises(SystemExit) as error:
        runpy.run_path(SCRIPT, run_name="__main__")
    assert error.value.code == 2
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize(
    "invalid", ["duplicate", "direct_task", "missing_task", "model"]
)
def test_cli_rejects_invalid_suite_without_echoing_input(
    tmp_path, monkeypatch, capsys, invalid
):
    suite = json.loads(EXAMPLE.read_text())
    case = suite["cases"][0]
    case["request"]["messages"][0]["content"] = "private prompt"
    if invalid == "duplicate":
        suite["cases"].append(case)
    elif invalid == "direct_task":
        suite["arms"]["baseline"]["send_task"] = True
    elif invalid == "missing_task":
        case.pop("task")
    else:
        case["request"]["model"] = "override"
    path = tmp_path / "suite.json"
    path.write_text(json.dumps(suite))
    monkeypatch.setattr(sys, "argv", [SCRIPT, str(path)])
    with pytest.raises(SystemExit) as error:
        runpy.run_path(SCRIPT, run_name="__main__")
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "Invalid suite" in message
    assert "private prompt" not in message


@pytest.mark.parametrize("preflight", [True, False])
def test_cli_separates_validation_from_inference(monkeypatch, capsys, preflight):
    paths = []

    def respond(request):
        paths.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer synthetic"
        if preflight:
            return httpx.Response(200, content=b"invalid")
        return httpx.Response(200, json={"model": "m", "choices": []})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)),
    )
    monkeypatch.setenv("API_TOKEN", "synthetic")
    mode = "--preflight" if preflight else "--run"
    monkeypatch.setattr(sys, "argv", [SCRIPT, str(EXAMPLE), mode])
    if preflight:
        with pytest.raises(SystemExit) as error:
            runpy.run_path(SCRIPT, run_name="__main__")
        assert error.value.code == 1
        assert paths == ["/v1/chat/completions/validate"] * 3
        report = json.loads(capsys.readouterr().out)
        assert report["inference_requests"] == 0
        assert {row["error"] for row in report["checks"]} == {
            "invalid_preflight_response"
        }
    else:
        runpy.run_path(SCRIPT, run_name="__main__")
        assert paths == ["/v1/chat/completions"] * 3
        assert all(
            not row["accepted"] for row in json.loads(capsys.readouterr().out)["trials"]
        )


@pytest.mark.parametrize("fields", [{"model": 1}, {"routing": {"retries": -1}}])
async def test_replay_rejects_invalid_routing_metadata(fields):
    def respond(request):
        assert request.headers["X-AI-Cache"] == "bypass"
        choice = {"message": {"content": "answer"}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice], **fields})

    case = benchmark["Case"](
        id="x", request={"messages": [{"role": "user", "content": "hi"}]}
    )
    arm = benchmark["Arm"](model="x/m", bypass_cache=True)
    async with httpx.AsyncClient(
        base_url="https://router.example", transport=httpx.MockTransport(respond)
    ) as client:
        row = await benchmark["trial"](client, arm, case)
    assert not row["accepted"]
    assert row["tokens"] is None


@pytest.mark.parametrize(
    "auxiliary,expected",
    [
        ([{"role": "classifier", "tokens": 3, "dispatched": True}], 8),
        ([{"role": "evaluator", "tokens": 4, "dispatched": False}], 5),
        ([{"role": "classifier", "dispatched": True}], None),
        ([{"role": "evaluator", "dispatched": True}], None),
    ],
)
async def test_replay_only_totals_complete_dispatched_usage(auxiliary, expected):
    case = benchmark["Case"](
        id="usage", request={"messages": [{"role": "user", "content": "hi"}]}
    )
    arm = benchmark["Arm"](model="intent")
    body = {
        "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
        "routing": {
            "attempts": [{"tokens": 5}, {"tokens": 2, "dispatched": False}],
            "decision_model": "judge",
            "decision_usage": {"total_tokens": 10},
            "auxiliary": auxiliary,
        },
    }
    async with httpx.AsyncClient(
        base_url="https://router.example",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
    ) as client:
        row = await benchmark["trial"](client, arm, case)
    assert row["accepted"]
    assert row["tokens"] == expected
    assert row["attempts"] == 1


async def test_rotated_replay_counts_attempts_and_excludes_failed_pairs():
    suite = benchmark["Suite"].model_validate_json(
        (ROOT / "examples/benchmark.json").read_bytes()
    )
    calls = []

    def send(request):
        payload = json.loads(request.content)
        model = payload["model"]
        calls.append(model)
        assert request.headers["x-ai-trace"] == "true"
        assert ("routing_task" in payload) == (model == "intent")
        bad = len(calls) == 3
        body = {
            "model": "answer",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": "{}" if bad else '{"name":"Sparrow"}'},
                }
            ],
            "usage": {"total_tokens": 7},
        }
        if model == "intent":
            body["routing"] = {
                "attempts": [{"tokens": 5}, {"tokens": 7}],
                "decision_model": "judge",
                "decision_cache": "miss" if bad else "hit",
                "decision_usage": {"total_tokens": 3} if bad else None,
            }
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(
        base_url="https://router.example", transport=httpx.MockTransport(send)
    ) as client:
        report = await benchmark["replay"](client, suite, 2)
    assert calls[3:] == calls[1:3] + calls[:1]
    intent = report["summary"]["intent"]
    assert intent["accepted"] == intent["paired_count"] == 1
    assert intent["tokens_per_accepted"] == 27
    assert report["summary"]["failover"]["tokens_per_accepted"] is None
    assert report["summary"]["baseline"]["tokens_per_accepted"] == 7
    assert "Sparrow" not in json.dumps(report)


async def test_replay_aggregate_usage_and_dry_validation():
    case = benchmark["Case"](
        id="x",
        task_id="extract",
        request={"messages": [{"role": "user", "content": "private"}]},
    )
    arm = benchmark["Arm"](model="strict", effort="low", send_task_id=True)

    def send(request):
        data = json.loads(request.content)
        assert data["task_id"] == "extract"
        assert data["reasoning_effort"] == "low"
        if request.url.path.endswith("/validate"):
            return httpx.Response(
                200,
                json={
                    "valid": True,
                    "eligible_candidates": 2,
                    "measurement": {"supported": True},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [
                    {"message": {"content": "accepted"}, "finish_reason": "stop"}
                ],
                "routing": {
                    "total_tokens": 13,
                    "usage_estimate_usd": 0.002,
                    "attempts": [{"tokens": 2}, {"tokens": 4}],
                    "auxiliary": [
                        {"role": "evaluator", "tokens": 4, "dispatched": True},
                        {"role": "classifier", "tokens": 3, "dispatched": True},
                    ],
                },
            },
        )

    async with httpx.AsyncClient(
        base_url="https://router.example", transport=httpx.MockTransport(send)
    ) as client:
        preview = await benchmark["trial"](client, arm, case, preflight=True)
        assert preview["valid"]
        assert preview["measurement"]
        assert preview["eligible"] == 2
        suite = benchmark["Suite"](arms={"first": arm, "second": arm}, cases=[case])
        result = await benchmark["replay"](client, suite, 2)
    stats = result["summary"]["second"]
    assert stats["accepted"] == 2
    assert stats["tokens_per_accepted"] == 13
    assert stats["usd_per_accepted"] == 0.002
    assert stats["retries"] == 2
    assert "private" not in json.dumps(result)
    assert result["trials"][0]["evaluator_tokens"] == 4
    assert result["trials"][0]["classifier_tokens"] == 3


async def test_comparisons_apply_case_schema_to_both_targets():
    import pytest
    from pydantic import ValidationError

    arms = {
        "baseline": benchmark["Arm"](model="a/m"),
        "named": benchmark["Arm"](model="summarize"),
    }
    case = benchmark["Case"](
        id="summary",
        request={
            "messages": [{"role": "user", "content": "Summary"}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "result",
                    "schema": {"type": "object", "required": ["summary"]},
                },
            },
            "validation_schema": {
                "properties": {"summary": {"type": "string", "maxLength": 500}}
            },
        },
    )
    suite = benchmark["Suite"](arms=arms, cases=[case])
    outputs = iter(
        [
            json.dumps({"summary": "a" * 501}),
            json.dumps({"summary": "a" * 500}),
            "{}",
            '{"summary":"1","summary":"2"}',
        ]
    )

    def send(request):
        data = json.loads(request.content)
        assert ("validation_schema" in data) == ("/" not in data["model"])
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": next(outputs)}}
                ],
                "usage": {"total_tokens": 10},
            },
        )

    async with httpx.AsyncClient(
        base_url="https://router.example", transport=httpx.MockTransport(send)
    ) as client:
        result = await benchmark["replay"](client, suite, 2)
    assert [r["accepted"] for r in result["trials"]] == [False, True, False, False]
    case.request["deadline_ms"] = 1000
    with pytest.raises(ValidationError, match="Direct baselines cannot enforce"):
        benchmark["Suite"](arms=arms, cases=[case])


async def test_replay_validates_router_evidence_and_excludes_partial_outputs():
    case = benchmark["Case"](
        id="check",
        request={"messages": [{"role": "user", "content": "question"}]},
        require_search=True,
    )
    arm = benchmark["Arm"](model="check")
    calls = []
    changes = iter(
        [
            {"error": {"code": "failed"}},
            {"web_search_calls": "0"},
            {"web_search_calls": -1},
            {"web_search_calls": True},
            {"routing": {"outcome": "failed", "total_tokens": 11}},
            {"routing": {"total_tokens": False, "usage_estimate_usd": -1}},
            {"routing": {"total_tokens": 0}},
            {},
        ]
    )

    def send(request):
        calls.append(request.headers.get("Idempotency-Key"))
        if request.url.path.endswith("/validate"):
            return httpx.Response(200, json={"valid": "false"})
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [
                    {"message": {"content": "private"}, "finish_reason": "stop"}
                ],
                "routing": {"total_tokens": 11},
                "web_search_calls": 1,
                **next(changes),
            },
        )

    async with httpx.AsyncClient(
        base_url="https://router.example", transport=httpx.MockTransport(send)
    ) as client:
        check = await benchmark["trial"](client, arm, case, preflight=True)
        suite = benchmark["Suite"](arms={"a": arm, "b": arm}, cases=[case])
        result = await benchmark["replay"](client, suite, 4)
    assert not check["valid"]
    assert not calls[0]
    assert all(calls[1:])
    assert len(set(calls[1:])) == 8
    trials = result["trials"]
    assert [t["accepted"] for t in trials] == [False] * 5 + [True] * 3
    assert trials[5]["usage_estimate_usd"] is None
    assert all(trials[i]["tokens"] is None for i in (5, 6))
    # Rotation puts both missing counters on the second arm. The other
    # arm still pays for all three rejected answers and one acceptance.
    assert result["summary"]["b"]["unknown_usage"] == 2
    assert result["summary"]["b"]["tokens_per_accepted"] is None
    assert result["summary"]["a"]["tokens_per_accepted"] == 44
    assert "private" not in json.dumps(result)


async def test_replay_rejects_ambiguous_envelopes_before_scoring():
    case = benchmark["Case"](
        id="x", request={"messages": [{"role": "user", "content": "test"}]}
    )
    arm = benchmark["Arm"](model="x/m")

    def send(request):
        return httpx.Response(
            200,
            content=b'{"choices":[],"choices":[{"message":{"content":"private"},"finish_reason":"stop"}],"usage":{"total_tokens":7}}',
        )

    async with httpx.AsyncClient(
        base_url="https://router.example", transport=httpx.MockTransport(send)
    ) as client:
        row = await benchmark["trial"](client, arm, case)
    assert not row["accepted"]
    assert row["tokens"] is None
    assert "private" not in json.dumps(row)
