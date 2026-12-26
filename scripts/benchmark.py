"""Explicit replay of curated examples. Never mirror live traffic or print content."""

import argparse
import asyncio
import json
import math
import os
import secrets
import sys
import time
from collections import Counter
from pathlib import Path
from statistics import median

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

# Run from a checkout with the backend environment. Share the exact bounded
# schema checks used by the web evaluator, including for direct baselines.
backend = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(backend))
from inference.policies import LIMIT_FIELDS
from inference.replay_checks import accepted, compile_checks
from protocols.contracts import unique_object


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Arm(Strict):
    model: str = Field(pattern=r"^(?:[A-Za-z0-9_-]{1,48}/.+|[A-Za-z0-9_-]{1,48})$")
    send_task: bool = False
    send_task_id: bool = False
    effort: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    bypass_cache: bool = False


class Case(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    task: str = Field(default="", max_length=2048)
    task_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,96}$")
    request: dict
    expected_json: dict | None = None
    contains: list[str] = Field(default_factory=list)
    require_search: bool = False


class Suite(Strict):
    arms: dict[str, Arm] = Field(min_length=2, max_length=10)
    cases: list[Case] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def check(self):
        if len({c.id for c in self.cases}) != len(self.cases):
            raise ValueError("duplicate case")
        direct = [arm for arm in self.arms.values() if "/" in arm.model]
        if any(arm.send_task or arm.send_task_id for arm in direct):
            raise ValueError("Direct baselines do not accept task fields")
        for case in self.cases:
            if direct and case.request.keys() & LIMIT_FIELDS:
                raise ValueError("Direct baselines cannot enforce alias limits")
            compile_checks(case.request)
            if any(a.send_task for a in self.arms.values()) and not case.task.strip():
                raise ValueError("missing routing task")
            if not case.request.get("messages") or set(case.request) & {
                "model",
                "stream",
                "stream_options",
                "routing_task",
                "task_id",
                "provider",
            }:
                raise ValueError("invalid replay payload")
        return self


def reported(value):
    return value if type(value) is int and value > 0 else None


def price(value):
    return value if type(value) in (float, int) and 0 <= value < math.inf else None


def replay_request(arm, case, preflight):
    payload = {**case.request, "model": arm.model}
    if "/" in arm.model:
        payload.pop("validation_schema", None)
    if arm.send_task:
        payload["routing_task"] = case.task
    if arm.send_task_id:
        payload["task_id"] = case.task_id or case.id
    if arm.effort:
        payload["reasoning_effort"] = arm.effort
    headers = {"X-AI-Trace": "true", "X-AI-Evaluation": "true"}
    if not preflight:
        # Repeats are intentionally distinct jobs. A proxy replay of the same
        # POST must not generate or charge for an extra answer.
        headers["Idempotency-Key"] = secrets.token_hex(16)
    if arm.bypass_cache:
        headers["X-AI-Cache"] = "bypass"
    return payload, headers


def preflight_result(response, body):
    return {
        "status": response.status_code,
        "valid": response.is_success
        and body.get("valid") is True
        and not body.get("error"),
        "error": (
            (body.get("error") or {}).get("code")
            if not response.is_success
            else body.get("error")
        ),
        "eligible": body.get("eligible_candidates"),
        "measurement": body.get("measurement", {}).get("supported"),
    }


def auxiliary_tokens(trace, role):
    return [
        reported(entry.get("tokens"))
        for entry in trace.get("auxiliary", [])
        if entry.get("role") == role and entry.get("dispatched")
    ]


def token_sum(counts):
    if all(type(n) is int and n >= 0 for n in counts):
        return sum(counts)
    return None


def classifier_tokens(arm, trace):
    if "auxiliary" in trace:
        return token_sum(auxiliary_tokens(trace, "classifier"))
    if "/" not in arm.model and not trace:
        return None
    if trace.get("decision_model") and trace.get("decision_cache") != "hit":
        return reported((trace.get("decision_usage") or {}).get("total_tokens"))
    return 0


def record_usage(row, arm, body, success):
    trace = body.get("routing", {})
    attempts = [a for a in trace.get("attempts", []) if a.get("dispatched", True)]
    counts = [reported(a.get("tokens")) for a in attempts] or [
        reported((body.get("usage") or {}).get("total_tokens"))
    ]
    classifier = classifier_tokens(arm, trace)
    costs = auxiliary_tokens(trace, "evaluator")
    model = body.get("model")
    retries = trace.get("retries", max(0, len(attempts) - 1))
    if model is not None and not isinstance(model, str):
        raise ValueError
    if type(retries) is not int or retries < 0:
        raise ValueError
    row.update(
        model=model,
        error=(body.get("error") or {}).get("code"),
        variant=trace.get("variant"),
        outcome=trace.get("outcome"),
        usage_estimate_usd=price(trace.get("usage_estimate_usd")),
        retries=retries,
        evaluator_tokens=token_sum(costs),
        policy_id=trace.get("policy_id"),
        searches=sum(a.get("searches", 0) for a in attempts),
        web_operations=sum(a.get("web_operations", 0) for a in attempts),
        revision=trace.get("policy_revision"),
        attempts=len(attempts) or int(success),
        cache=trace.get("decision_cache"),
        classifier_tokens=classifier,
        answer_tokens=counts,
        trace_id=trace.get("trace_id"),
    )
    total = (
        trace["total_tokens"]
        if "total_tokens" in trace
        else token_sum([classifier, *counts, *costs])
    )
    row["tokens"] = reported(total)


async def trial(client, arm, case, *, preflight=False):
    checks = await asyncio.to_thread(compile_checks, case.request)
    payload, headers = replay_request(arm, case, preflight)
    start = time.monotonic()
    row = {
        "accepted": False,
        "status": "transport_error",
        "tokens": None,
        "usage_estimate_usd": None,
        "retries": 0,
    }
    try:
        response = await client.post(
            "/v1/chat/completions" + ("/validate" if preflight else ""),
            json=payload,
            headers=headers,
        )
        row["status"] = response.status_code
        body = json.loads(response.content, object_pairs_hook=unique_object)
        if preflight:
            return preflight_result(response, body)
        record_usage(row, arm, body, response.is_success)
        row["accepted"] = response.is_success and await asyncio.to_thread(
            accepted, body, case, checks
        )
    except (
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        if preflight:
            return {
                "status": row["status"],
                "valid": False,
                "error": "invalid_preflight_response",
            }
    row["ms"] = round(1000 * (time.monotonic() - start))
    return row


def latency_percentile(latency, percentile):
    return latency[math.ceil(len(latency) * percentile) - 1] if latency else None


def arm_summary(group, baseline, cases):
    valid = [r for r in group if r["accepted"]]
    latency = sorted(r["ms"] for r in valid)
    paired = [
        r["ms"] - baseline[r["case"], r["repeat"]]
        for r in valid
        if (r["case"], r["repeat"]) in baseline
    ]
    unknown = sum(r["tokens"] is None for r in group)
    priced = all(r["usage_estimate_usd"] is not None for r in group)
    return {
        "retries": sum(r["retries"] for r in group),
        "p99_ms": latency_percentile(latency, 0.99),
        "tokens": None if unknown else sum(r["tokens"] for r in group),
        "usd_per_accepted": (
            sum(r["usage_estimate_usd"] for r in group) / len(valid)
            if priced and valid
            else None
        ),
        "acceptance_pct": round(100 * len(valid) / len(group), 2),
        "accepted": len(valid),
        "total": len(group),
        "unknown_usage": unknown,
        "tokens_per_accepted": (
            sum(r["tokens"] for r in group) / len(valid)
            if valid and not unknown
            else None
        ),
        "median_ms": median(latency) if valid else None,
        "p95_ms": latency_percentile(latency, 0.95),
        "paired_count": len(paired),
        "paired_median_delta_ms": median(paired) if paired else None,
        "models_by_case": {
            case.id: dict(
                Counter(
                    r["model"] for r in group if r["case"] == case.id and r.get("model")
                )
            )
            for case in cases
        },
    }


async def replay(client, suite, repeats):
    arms = list(suite.arms)
    rows = []
    baseline = {}
    for i in range(repeats):
        for j, case in enumerate(suite.cases):
            offset = (i + j) % len(arms)
            for name in arms[offset:] + arms[:offset]:
                row = await trial(client, suite.arms[name], case)
                rows.append(dict(row, arm=name, case=case.id, repeat=i))
                if name == arms[0] and row["accepted"]:
                    baseline[case.id, i] = row["ms"]
    summary = {
        name: arm_summary([r for r in rows if r["arm"] == name], baseline, suite.cases)
        for name in arms
    }
    return {"baseline": arms[0], "summary": summary, "trials": rows}


def checked_origin(p, address):
    url = httpx.URL(address)
    if (
        url.userinfo
        or url.path != "/"
        or url.query
        or url.fragment
        or not (
            url.scheme == "https"
            or (url.scheme == "http" and url.host in ("localhost", "127.0.0.1", "::1"))
        )
    ):
        p.error("Provide an HTTPS origin or loopback HTTP origin")
    return url


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("suite", type=Path)
    p.add_argument(
        "--run", action="store_true", help="Send potentially billable requests"
    )
    p.add_argument(
        "--preflight",
        action="store_true",
        help="Check authorized request shapes without generation",
    )
    p.add_argument("--base-url", default="http://localhost:4501")
    p.add_argument("--repeats", type=int, default=1)
    args = p.parse_args()
    try:
        suite = Suite.model_validate(
            json.loads(
                await asyncio.to_thread(args.suite.read_bytes),
                object_pairs_hook=unique_object,
            )
        )
    except (ValueError, RecursionError):
        p.error("Invalid suite. Check examples/benchmark.json")
    count = len(suite.arms) * len(suite.cases) * args.repeats
    if not 1 <= count <= 1000:
        p.error("Choose between 1 and 1000 requests")
    if args.preflight and (args.run or args.repeats != 1):
        p.error("Preflight is a separate single pass")
    if not args.run and not args.preflight:
        print(json.dumps({"planned_requests": count, "sent": 0}))
        return
    url = checked_origin(p, args.base_url)
    token = os.getenv("API_TOKEN")
    if not token:
        p.error("Set API_TOKEN")
    async with httpx.AsyncClient(
        base_url=url,
        headers={"Authorization": "Bearer " + token},
        trust_env=False,
        timeout=240,
    ) as client:
        if args.preflight:
            checks = [
                {
                    "case": case.id,
                    "arm": name,
                    **(await trial(client, arm, case, preflight=True)),
                }
                for name, arm in suite.arms.items()
                for case in suite.cases
            ]
            print(json.dumps({"checks": checks, "inference_requests": 0}, indent=2))
            if not all(c.get("valid") for c in checks):
                raise SystemExit(1)
        else:
            print(json.dumps(await replay(client, suite, args.repeats), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
