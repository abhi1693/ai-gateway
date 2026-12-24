import json
import time

import httpx
import pytest
from catalog_sync import insights
from config.settings import Alias, FeatureFlags, FeaturePolicy, Settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference import routing
from inference.service import Router
from pydantic import ValidationError
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

DATA = {"model": "test", "messages": [{"role": "user", "content": "hi"}]}
AUTH = {"Authorization": "Bearer air_test"}


def config(**options):
    return Settings(
        providers={
            k: {"provider_id": "groq", "base_url": f"https://{k}.example/v1"}
            for k in ["a", "b"]
        },
        projects={"app": {"providers": ["a", "b"]}},
        aliases={
            "test": {
                "strategy": "balanced",
                "targets": [{"connection": n, "catalog": True} for n in ("a", "b")],
                **options,
            }
        },
    )


def detail(price, quality, latency, throughput):
    values = {
        "input_usd": price,
        "output_usd": price,
        "intelligence_index": quality,
        "context": 8192,
    }
    return {
        "insights": {
            "m": {
                "values": values,
                "sources": dict.fromkeys(values, "Provider"),
                "windows": {
                    "24h": {
                        "duration_ms": latency,
                        "success_pct": 97,
                        "output_per_second": throughput,
                    }
                },
            }
        }
    }


def scores(cfg, **kw):
    return routing.rank(
        cfg.aliases["test"],
        cfg,
        {"a": {"m"}, "b": {"m"}},
        kw.pop("details", {"a": detail(2, 88, 90, 10), "b": detail(4, 65, 70, 13)}),
        DATA,
        100,
        100,
        context=routing.RankingContext(**kw),
    )


@pytest.mark.parametrize(
    ("strategy", "winner"),
    [
        ("lowest_cost", "a"),
        ("highest_quality", "a"),
        ("fastest", "b"),
        ("highest_throughput", "b"),
        ("balanced", "a"),
    ],
)
def test_strategy(strategy, winner):
    rows = scores(config(strategy=strategy))
    assert rows[0].connection == winner
    assert rows[0].status == "selected"
    assert rows[0].score > rows[1].score


def test_exclusions_precede_capability_and_cost_checks():
    def unexpected(*args):
        pytest.fail("Excluded candidates must not reach capability or cost checks")

    rows = scores(
        config(),
        disabled={"a": {"m"}},
        policy=Policy(models=["other"]),
        attempted={("a", "m", None), ("b", "m", None)},
        capabilities=unexpected,
        financial=unexpected,
    )
    assert {row.connection: row.reason for row in rows} == {
        "a": "Model disabled",
        "b": "Model not granted",
    }
    assert all(row.status == "excluded" for row in rows)


def test_constraints_and_missing_values():
    cfg = config(
        strategy="custom",
        weights={**dict.fromkeys(routing.BALANCED, 0), "latency": 100},
    )
    assert scores(cfg)[0].connection == "b"
    for constraint in [
        {"min_context": 10000},
        {"min_success_pct": 98},
        {"max_latency_ms": 30},
        {"max_cost_usd": 0.0001},
    ]:
        assert all(x.status == "excluded" for x in scores(config(**constraint)))
    details = {"a": detail(0, 22, 1, 99), "b": {}}
    details["a"]["insights"]["m"]["stale"] = ["Provider"]
    assert all(
        x.status == "excluded" for x in scores(config(max_cost_usd=1), details=details)
    )
    assert scores(config(), details={"a": {}, "b": {}})[0].connection == "a"
    details["b"]["subscription"] = True
    assert (
        scores(config(prefer_subscriptions=True), details=details)[0].connection == "b"
    )
    details["b"]["quota"] = {"checked_at": time.time(), "windows": [{"remaining": 0}]}
    assert (
        scores(config(prefer_subscriptions=True), details=details)[0].connection == "a"
    )
    assert scores(cfg, disabled={"b": ["m"]})[0].connection == "a"
    assert (
        scores(cfg, capabilities=lambda n, *_: "Connection busy" if n == "b" else None)[
            0
        ].connection
        == "a"
    )
    invalid_weights = dict.fromkeys(routing.BALANCED, 30)
    with pytest.raises(ValidationError):
        Alias(
            targets=[{"connection": "a", "model": "m"}],
            strategy="custom",
            weights=invalid_weights,
        )
    with pytest.raises(ValidationError):
        config(targets=[{"alias": "missing"}])
    with pytest.raises(ValidationError):
        Settings(
            providers={"t": {"base_url": "https://api.typesafe.ai/v1"}},
            aliases={"test": {"targets": [{"connection": "t", "model": "m"}]}},
            projects={"app": {"providers": ["t"]}},
        )


async def seed(storage, policy):
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.identity = "owner"
        row.registered_at = 1
        row.config = config(strategy="lowest_cost").model_dump()
        row.config["aliases"]["test"]["streaming"] = False
        s.add(
            db.ApiToken(
                owner="local",
                issued_to="owner",
                project="app",
                digest=db.digest("air_test"),
                id="test",
                label="test",
                policy=policy.model_dump(),
            )
        )
    async with AsyncSession(storage) as s:
        row = await s.get(db.Workspace, "local")
    await insights.persist(
        storage,
        row,
        [
            {"source": "provider/" + name, "models": {"m": "listed"}, "defaults": []}
            for name in ("a", "b")
        ],
        {
            name: {"m": {"input_usd": i, "output_usd": i}}
            for i, name in enumerate(("a", "b"), 1)
        },
        int(time.time()),
    )
    return row.revision


async def test_alias_honors_token_grants_and_rate_limit(storage):
    calls = []

    def send(req):
        calls.append(req.method)
        assert req.url.host == "b.example"
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}, {"id": "secret"}]})
        assert json.loads(req.content)["model"] == "m"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"total_tokens": 3},
            },
        )

    await seed(storage, Policy(connections=["provider/b"], models=["m"], rpm=1))
    app = FastAPI()
    app.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    with TestClient(app) as client:
        path = "/v1/chat/completions"
        ids = {m["id"] for m in client.get("/v1/models", headers=AUTH).json()["data"]}
        assert ids == {"b/m", "test"}
        preflight = client.post(path + "/validate", headers=AUTH, json=DATA).json()
        assert preflight["valid"]
        assert preflight["eligible_candidates"] == 1

        def ask(**fields):
            return client.post(path, headers=AUTH, json={**DATA, **fields})

        assert ask(provider="b").status_code == 400
        assert ask(model="missing").status_code == 404
        assert ask(stream=True).status_code == 403
        assert ask().json()["model"] == "test"
        assert ask().status_code == 429
        assert calls == ["GET", "POST"]


async def test_unavailable_catalog_does_not_stop_another_target(storage):
    await seed(storage, Policy())

    def send(req):
        if req.url.host == "a.example":
            assert req.method == "GET"
            return httpx.Response(503)
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    app = FastAPI()
    app.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    with TestClient(app) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=DATA)
        assert response.status_code == 200


def test_cross_provider_subscription_and_pinned_account():
    cfg = Settings(
        accounts={"one": {}, "two": {}},
        providers={"cloud": {"base_url": "https://api.groq.com/openai/v1"}},
        projects={"p": {"providers": ["codex", "cloud"], "pin": "one"}},
        aliases={
            "team": {
                "strategy": "round_robin",
                "targets": [{"connection": n, "model": "m"} for n in ("one", "two")],
            },
            "smart": {
                "strategy": "balanced",
                "targets": [{"connection": "cloud", "model": "m"}, {"alias": "team"}],
                "prefer_subscriptions": True,
            },
        },
    )
    project = cfg.projects["p"]
    catalogs = {n: {"m"} for n in routing.grants(cfg, project)}
    assert set(catalogs) == {"one", "cloud"}
    details = {"one": {"subscription": True}, "cloud": detail(1, 99, 20, 50)}

    def choose(**options):
        return routing.rank(
            cfg.aliases["smart"], cfg, catalogs, details, {**DATA, **options}, 100, 200
        )

    rows = choose()
    assert rows[0].connection == "one"
    assert rows[0].alias_path[-1] == "team"
    assert rows[-1].reason == "Connection not granted"
    assert choose(max_tokens=200)[0].connection == "cloud"
    details["one"]["quota"] = {
        "checked_at": time.time(),
        "windows": [{"used_percent": 100, "resets_at": time.time() + 3600}],
    }
    assert choose()[0].connection == "cloud"
    assert choose(web_search_options={})[0].connection == "cloud"
    cfg.features["cloud"] = FeaturePolicy(defaults=FeatureFlags(web_search=False))
    assert all(r.status == "excluded" for r in choose(web_search_options={}))


async def test_alias_limit_fail_closed_and_no_dispatch(storage):
    await seed(storage, Policy())
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.config = config(max_cost_usd=0).model_dump()

    def send(req):
        assert req.method == "GET"
        return httpx.Response(200, json={"data": [{"id": "m"}, {"id": "no-price"}]})

    api = FastAPI()
    api.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    with TestClient(api) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=DATA)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "no_eligible_model"
    async with AsyncSession(storage) as s:
        assert not (await s.get(db.ApiToken, db.digest("air_test"))).activity


@pytest.mark.parametrize("strategy", ["fastest", "highest_throughput"])
def test_performance_fallback(strategy):
    cold = {"a": {}, "b": {}}
    assert all(
        c.status == "excluded" for c in scores(config(strategy=strategy), details=cold)
    )
    cfg = config(strategy=strategy, fallback_model="m")
    winner = scores(cfg, details=cold)[0]
    assert winner.status == "selected"
    assert winner.reason.startswith("Fallback")
    assert winner.score is None
    observed = detail(1, 12, 400, 32)
    assert scores(cfg, details={"a": {}, "b": observed})[0].connection == "b"
    observed["insights"]["m"]["windows"]["24h"]["success_pct"] = 0
    assert scores(cfg, details={"a": observed, "b": {}})[0].connection == "b"
    for rule in (
        {"max_latency_ms": 200},
        {"min_success_pct": 90},
        {"max_cost_usd": 1},
        {"fallback_model": "other"},
    ):
        strict = config(**{"strategy": strategy, "fallback_model": "m", **rule})
        assert all(c.status == "excluded" for c in scores(strict, details=cold))
    with pytest.raises(ValidationError):
        config(
            strategy=strategy,
            fallback_model="m",
            targets=[{"connection": "a", "model": "other"}],
        )


async def seed_intent(storage, policy, jev=True):
    rev = await seed(storage, policy)
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        raw = json.loads(json.dumps(row.config))
        raw["providers"]["judge"] = (
            {"provider_id": "typesafe", "base_url": "https://api.typesafe.ai/v1"}
            if jev
            else {"provider_id": "groq", "base_url": "https://judge.example/v1"}
        )
        raw["projects"]["app"].update(providers=["a", "b", "judge"], concurrency=1)
        raw["aliases"]["test"].update(
            strategy="intent",
            decision={
                "connection": "judge",
                "model": "jev-latest" if jev else "classifier",
            },
        )
        row.config = raw
    return rev


def classifier(calls, *, invalid=False, revoke=None):
    async def send(request):
        host = request.url.host
        jev = host == "api.typesafe.ai"
        if request.method == "GET":
            return httpx.Response(
                200,
                json=(
                    {"models": [{"name": "jev-latest"}]}
                    if jev
                    else {
                        "data": [
                            {"id": "classifier" if host == "judge.example" else "m"}
                        ]
                    }
                ),
            )
        body = json.loads(request.content)
        calls.append(host)
        if host in ("judge.example", "api.typesafe.ai"):
            assert "private history" not in request.content.decode()
            if revoke:
                async with AsyncSession(revoke) as s, s.begin():
                    (await s.get(db.Workspace, "local")).revision += 1
            values = {
                "reasoning": 0.1,
                "routine": 2 if invalid else 0.94,
                "extraction": 0.1,
                "research": 0.2,
            }
            if jev:
                assert body["state"] == "hi"
                assert set(body["questions"]) == set(values)
                assert request.url.path == "/v1/systemone"
                return httpx.Response(
                    200,
                    json={
                        "model": "jev-v1",
                        "answers": {
                            k: {"type": "noul", "noul": v} for k, v in values.items()
                        },
                        "usage": {"input_tokens": 10, "output_tokens": 2},
                    },
                )
            assert body["messages"][-1]["content"] == "hi"
            content = json.dumps(values)
        else:
            assert body["model"] == "m"
            content = "ok"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 12},
            },
        )

    return httpx.MockTransport(send)


@pytest.mark.parametrize("jev", [True, False])
async def test_intent_live(storage, jev):
    calls = []
    await seed_intent(storage, Policy(rpm=1, budget=50), jev)
    api = FastAPI()
    api.mount("/", Router(storage, transport=classifier(calls)))
    with TestClient(api) as client:
        data = {
            **DATA,
            "messages": [
                {"role": "system", "content": "private history"},
                *DATA["messages"],
            ],
        }
        r = client.post("/v1/chat/completions", headers=AUTH, json=data)
        assert r.status_code == 200, r.text
        assert r.json()["model"] == "test"
        assert (
            client.post("/v1/chat/completions", headers=AUTH, json=data).status_code
            == 429
        )
    assert calls == ["api.typesafe.ai" if jev else "judge.example", "a.example"]
    async with AsyncSession(storage) as s:
        activity = (await s.get(db.ApiToken, db.digest("air_test"))).activity
        assert activity["requests"] == 1
        assert activity["month"]["tokens"] == 24


@pytest.mark.parametrize(
    ("case", "status"),
    [("budget", 429), ("invalid", 502), ("grant", 403), ("revision", 409)],
)
async def test_intent_fails_closed(storage, case, status):
    calls = []
    await seed_intent(
        storage,
        Policy(
            budget=10 if case == "budget" else None,
            models=["m"] if case == "grant" else None,
        ),
    )
    api = FastAPI()
    api.mount(
        "/",
        Router(
            storage,
            transport=classifier(
                calls,
                invalid=case == "invalid",
                revoke=storage if case == "revision" else None,
            ),
        ),
    )
    with TestClient(api) as client:
        r = client.post("/v1/chat/completions", headers=AUTH, json=DATA)
        assert r.status_code == status, r.text
    assert calls == ([] if case == "grant" else ["api.typesafe.ai"])


@pytest.mark.parametrize("content", ["null", "[]", "true", "0.9", '"routine"'])
def test_intent_rejects_non_object_json(content):
    from fastapi import HTTPException
    from inference import intent

    choice = {"message": {"content": content}, "finish_reason": "stop"}
    with pytest.raises(HTTPException) as exc:
        intent.parse("/v1/chat/completions", {"model": "decision", "choices": [choice]})
    assert exc.value.status_code == 502
    assert exc.value.detail == "invalid_decision_response"


def test_intent_changes_winner():
    from inference import intent

    cfg = config(strategy="intent", decision={"connection": "a", "model": "m"})
    for task, expected in [("reasoning", "a"), ("routine", "b"), ("balanced", "b")]:
        probabilities = {k: 0.95 if k == task else 0.2 for k in intent.QUESTIONS}
        assessment = intent.parse(
            "/v1/chat/completions",
            {
                "model": "decision",
                "choices": [
                    {
                        "message": {"content": json.dumps(probabilities)},
                        "finish_reason": "stop",
                    }
                ],
            },
        )
        rows = scores(
            cfg,
            assessment=assessment,
            details={"a": detail(4, 88, 90, 10), "b": detail(1, 65, 70, 13)},
        )
        assert assessment.task == task
        assert rows[0].connection == expected


def test_intent_requires_explicit_valid_connection():
    with pytest.raises(ValidationError):
        config(strategy="intent")
    with pytest.raises(ValidationError):
        config(strategy="intent", decision={"connection": "gone", "model": "m"})
    with pytest.raises(ValidationError):
        config(strategy="balanced", decision={"connection": "a", "model": "m"})


def test_intent_prefers_confirmed_capability_on_tie():
    from inference import intent

    cfg = config(strategy="intent", decision={"connection": "a", "model": "m"})
    probabilities = {k: float(k == "extraction") for k in intent.QUESTIONS}
    assessment = intent.parse(
        "/v1/chat/completions",
        {
            "model": "judge",
            "choices": [
                {
                    "message": {"content": json.dumps(probabilities)},
                    "finish_reason": "stop",
                }
            ],
        },
    )
    details = {name: detail(1, 50, 42, 10) for name in ("a", "b")}
    info = details["b"]["insights"]["m"]
    info["values"]["structured_outputs"] = True
    info["sources"]["structured_outputs"] = "Provider"
    assert scores(cfg, details=details, assessment=assessment)[0].connection == "b"
    assert scores(cfg, details=details)[0].connection == "a"


@pytest.mark.parametrize(
    ("routine", "reasoning", "expected"),
    [
        (0.5, 0.1, "routine"),
        (0.5, 0.3, "routine"),
        (0.49, 0.1, "routine"),
        (0.19, 0.01, "balanced"),
        (0.42, 0.23, "balanced"),
        (0.42, 0.22, "routine"),
        (0.5, 0.31, "balanced"),
        (0.8, 0.8, "balanced"),
        (0.2, 0.7, "reasoning"),
    ],
)
def test_intent_lead(routine, reasoning, expected):
    from inference import intent

    probabilities = {
        "reasoning": reasoning,
        "research": 0.09,
        "extraction": 0.06,
        "routine": routine,
    }
    result = intent.parse(
        "/v1/systemone",
        {
            "model": "jev-1.14.0",
            "answers": {k: {"noul": v} for k, v in probabilities.items()},
        },
    )
    assert result.task == expected


def test_email_subscription_tie():
    from inference import intent

    result = intent.parse(
        "/v1/systemone",
        {
            "model": "jev-1.14.0",
            "answers": {
                k: {"noul": v}
                for k, v in {
                    "reasoning": 0.10,
                    "research": 0.09,
                    "extraction": 0.06,
                    "routine": 0.50,
                }.items()
            },
        },
    )
    cfg = config(
        strategy="intent",
        decision={"connection": "a", "model": "judge"},
        prefer_subscriptions=True,
    )
    alias = cfg.aliases["test"]
    facts = {
        m: {
            "values": {"intelligence_index": v},
            "sources": {"intelligence_index": "Provider"},
        }
        for m, v in {"luna": 24, "astra": 64, "terra": 51}.items()
    }

    def rank(disabled=()):
        return routing.rank(
            alias,
            cfg,
            {"a": set(facts)},
            {"a": {"subscription": True, "insights": facts}},
            DATA,
            256,
            4096,
            context=routing.RankingContext(assessment=result, disabled={"a": disabled}),
        )

    assert rank()[0].score == 45
    assert "3 models tied" in rank()[0].reason
    alias.routine_tiebreak = "terra"
    assert rank()[0].model == "terra"
    assert rank(["terra"])[0].model != "terra"
    facts["luna"]["windows"] = {"24h": {"duration_ms": 200}}
    assert rank()[0].model == "luna"


def test_poem_jev_scores_keep_raw_confidence():
    from inference import intent

    values = {"reasoning": 0.08, "research": 0.03, "extraction": 0.03, "routine": 0.42}
    result = intent.parse(
        "/v1/systemone",
        {
            "model": "jev-1.14.0",
            "answers": {k: {"noul": v} for k, v in values.items()},
        },
    )
    assert result.task == "routine"
    assert result.confidence == 0.42
    assert "34 percentage points" in result.explanation
    assert result.weights.quality == 0


@pytest.mark.parametrize("jev", [True, False])
async def test_task_description_isolated_and_effort_checked_before_decision(
    storage, jev
):
    await seed_intent(storage, Policy(), jev)
    calls = []
    upstream = classifier(calls)
    evidence = [{"role": "user", "content": '{"private history": "evidence"}'}]

    async def send(request):
        if request.url.host in ("a.example", "b.example"):
            if request.method == "GET":
                levels = ["low"] if request.url.host == "a.example" else ["high"]
                return httpx.Response(
                    200,
                    json={"data": [{"id": "m", "supported_reasoning_efforts": levels}]},
                )
            body = json.loads(request.content)
            assert body["messages"] == evidence
            assert "routing_task" not in body
            assert body["reasoning_effort"] == "high"
        return await upstream.handle_async_request(request)

    app = FastAPI()
    app.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    with TestClient(app) as client:
        data = {**DATA, "messages": evidence, "routing_task": "hi"}
        for override in [
            {"reasoning_effort": "none"},
            {"routing_task": " "},
            {"routing_task": "x" * 2049},
            {"model": "a/m"},
        ]:
            res = client.post(
                "/v1/chat/completions", headers=AUTH, json={**data, **override}
            )
            assert res.status_code == 400
            if "reasoning_effort" in override:
                assert res.json()["error"]["code"] == "unsupported_reasoning_effort"
        assert not calls
        response = client.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={**data, "reasoning_effort": "high"},
        )
        assert response.status_code == 200, response.text
        assert calls == ["api.typesafe.ai" if jev else "judge.example", "b.example"]


async def test_capability_contract_is_authenticated_and_local(storage):
    await seed(storage, Policy())
    api = FastAPI()
    api.mount(
        "/",
        Router(
            storage,
            transport=httpx.MockTransport(
                lambda _: pytest.fail("unexpected upstream request")
            ),
        ),
    )
    with TestClient(api) as client:
        for endpoint, method in (
            ("models", "GET"),
            ("chat/completions", "POST"),
            ("systemone", "POST"),
        ):
            path = "/v1/" + endpoint
            assert client.options(path).status_code == 401
            result = client.options(path, headers=AUTH)
            assert result.status_code == 200
            assert result.headers["cache-control"] == "no-store"
            assert result.headers["allow"] == method + ", OPTIONS"
            assert result.json()["method"] == method
        chat = client.options("/v1/chat/completions", headers=AUTH).json()
        assert chat["required"] == ["model", "messages"]
        assert "routing_task" in chat["parameters"]
        assert chat["project_max_tokens"] == 4096
        assert (
            client.options(
                "/v1/chat/completions?model=a&model=b", headers=AUTH
            ).status_code
            == 400
        )


@pytest.mark.parametrize("judge", [False, True])
async def test_alias_capabilities_respect_grants_and_never_infer(storage, judge):
    await seed_intent(
        storage,
        Policy(
            connections=["provider/b"] + (["provider/judge"] if judge else []),
            models=["m", "jev-latest"],
            rpm=1,
        ),
    )
    calls = []

    def send(req):
        calls.append((req.method, req.url.host))
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "m", "supported_reasoning_efforts": ["low", "high"]},
                    {"id": "secret"},
                ]
            },
        )

    api = FastAPI()
    api.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    with TestClient(api) as client:

        def options(model):
            return client.options(
                "/v1/chat/completions", params={"model": model}, headers=AUTH
            )

        assert options("a/m").status_code == 404
        r = options("test")
        if not judge:
            assert r.status_code == 404
            assert not calls
            return
        assert r.status_code == 200, r.text
        result = r.json()
        assert result["strategy"] == "intent"
        assert result["routing_task"]["classifier_only"]
        assert result["common_reasoning_efforts"] == ["high", "low"]
        assert "routing_task" in result["common_parameters"]
        assert "stream" not in result["common_parameters"]
        assert result["variants"][0]["candidates"] == 1
        assert "secret" not in r.text
        assert "judge" not in r.text
        assert options("b/secret").status_code == 404
        direct = options("b/m").json()
        assert "stream" in direct["common_parameters"]
        assert "routing_task" not in direct["common_parameters"]
        assert calls == [("GET", "b.example")]
    async with AsyncSession(storage) as s:
        assert not (await s.get(db.ApiToken, db.digest("air_test"))).activity


async def update_alias(storage, **kwargs):
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        raw = json.loads(json.dumps(row.config))
        raw["aliases"]["test"].update(kwargs)
        row.config = raw
        row.revision += 1


TRACE = {**AUTH, "X-AI-Trace": "true"}
CHAT = "/v1/chat/completions"


async def test_exact_classification_cache_and_policy_override(storage):
    await seed_intent(storage, Policy(budget=1000))
    await update_alias(storage, decision_cache_seconds=60, task_rules={"draft": ["m"]})
    calls = []
    api = FastAPI()
    api.mount("/", Router(storage, transport=classifier(calls)))
    with TestClient(api) as client:

        def send(task, headers=TRACE):
            res = client.post(
                CHAT, headers=headers, json={**DATA, "routing_task": task}
            )
            assert res.status_code == 200, res.text
            return res.json()["routing"]

        first = send("hi")
        assert first["decision_cache"] == "miss"
        assert first["decision_usage"]["total_tokens"] == 12
        hit = send("hi")
        assert hit["decision_cache"] == "hit"
        assert hit["task_id"] == first["task_id"]
        policy = send("draft")
        assert policy["task_rule"]
        assert "decision_model" not in policy
        assert send("hi", {**TRACE, "X-AI-Cache": "bypass"})["decision_cache"] == "off"
        await update_alias(storage, decision_cache_seconds=30)
        assert not client.get("/v1/traces", headers=AUTH).json()["data"]
        assert send("hi")["decision_cache"] == "miss"
        assert calls.count("api.typesafe.ai") == 3
        assert len(calls) == 8
    async with AsyncSession(storage) as s:
        activity = (await s.get(db.ApiToken, db.digest("air_test"))).activity
        assert activity["requests"] == 5
        assert activity["month"]["tokens"] == 96


@pytest.mark.parametrize("stream", [True, False])
async def test_validation_escalation_trace_and_feedback(storage, stream):
    await seed(storage, Policy(budget=100, rpm=1))
    await update_alias(
        storage,
        streaming=True,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("small", "large")],
        validate_output=True,
        max_attempts=2,
    )
    calls = []

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "large"}, {"id": "small"}]}
            )
        data = json.loads(req.content)
        assert not {"stream", "stream_options", "validation_schema"} & data.keys()
        calls.append(data["model"])
        text = "private invalid answer" if data["model"] == "small" else "ok"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({"angle": text}),
                        },
                    }
                ],
                "usage": {"total_tokens": 7},
            },
        )

    body = {
        **DATA,
        "stream": stream,
        "validation_schema": {
            "type": "object",
            "required": ["angle"],
            "properties": {"angle": {"type": "string", "maxLength": 4}},
        },
    }
    api = FastAPI()
    api.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    with TestClient(api) as client:
        result = client.post(CHAT, headers=TRACE, json=body)
        assert result.status_code == 200, result.text
        assert "private invalid answer" not in result.text
        assert "ok" in result.text
        assert calls == ["small", "large"]
        if stream:
            assert "[DONE]" in result.text
        else:
            assert result.json()["routing"]["attempts"][1]["validation"] == "passed"
        trace_id = result.headers["X-AI-Trace-ID"]
        traces = client.get("/v1/traces", headers=AUTH).json()["data"]
        assert traces[0]["trace_id"] == trace_id
        assert [x["tokens"] for x in traces[0]["attempts"]] == [7, 7]
        assert traces[0]["attempts"][0]["validation"] == "schema_mismatch"
        assert traces[0]["attempts"][1]["reported_model"] == "large"
        assert "angle" not in json.dumps(traces)
        feedback = {"trace_id": trace_id, "accepted": True, "score": 0.95}
        assert (
            client.post("/v1/feedback", headers=AUTH, json=feedback).status_code == 200
        )
        assert client.get("/v1/traces", headers=AUTH).json()["quality"] == [
            {
                "model": "large",
                "alias": "test",
                "task_id": None,
                "rated": 1,
                "accepted": 1,
                "mean_score": 0.95,
            }
        ]
        assert client.get("/v1/traces", headers=AUTH).json()["data"][0]["feedback"][
            "accepted"
        ]
        assert (
            client.post(
                "/v1/feedback", headers=AUTH, json={**feedback, "trace_id": "0" * 32}
            ).status_code
            == 404
        )
        assert client.post(CHAT, headers=TRACE, json=body).status_code == 429
    async with AsyncSession(storage) as s:
        activity = (await s.get(db.ApiToken, db.digest("air_test"))).activity
        assert activity["requests"] == 1
        assert activity["month"]["tokens"] == 14


@pytest.mark.parametrize(
    "case,expected",
    [
        ("budget", 429),
        ("disabled", 502),
        ("refusal", 502),
        ("invalid_schema", 400),
        ("upstream", 502),
    ],
)
async def test_escalation_boundaries(storage, case, expected):
    await seed(
        storage,
        Policy(
            budget=5 if case == "budget" else 100,
            models=["small"] if case == "disabled" else None,
        ),
    )
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("small", "large")],
        validate_output=True,
        max_attempts=2,
    )
    calls = []

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "large"}, {"id": "small"}]}
            )
        calls.append(json.loads(req.content)["model"])
        if case == "upstream":
            return httpx.Response(500)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": (
                            "content_filter" if case == "refusal" else "length"
                        ),
                        "message": {"content": "partial"},
                    }
                ],
                "usage": {"total_tokens": 7},
            },
        )

    api = FastAPI()
    api.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    with TestClient(api) as client:
        data = (
            DATA
            if case != "invalid_schema"
            else {**DATA, "validation_schema": {"$ref": "https://example.com"}}
        )
        r = client.post(CHAT, headers=TRACE, json=data)
        assert r.status_code == expected, r.text
        assert calls == ([] if case == "invalid_schema" else ["small"])
        assert "partial" not in r.text


def test_skip_reason_only_considers_earlier_excluded_alias_positions():
    selected = routing.Candidate(
        connection="a", target="a", model="m", positions=[1, 1], status="selected"
    )
    later = selected.model_copy(
        update={"positions": [1, 2], "status": "excluded", "reason": "Connection busy"}
    )
    earlier = later.model_copy(
        update={"positions": [1, 0], "reason": "Quota exhausted"}
    )
    eligible = earlier.model_copy(update={"status": "eligible"})
    assert routing.skip_reason([selected, later, eligible], selected) is None
    assert (
        routing.skip_reason([selected, later, earlier], selected) == "quota_exhausted"
    )


def test_cooling_precedes_busy_and_uses_earliest_recovery():
    from fastapi import HTTPException

    rows = [
        routing.Candidate(
            connection=name, target=name, model="m", status="excluded", reason=reason
        )
        for name, reason in (
            ("a", "Connection busy"),
            ("b", "Connection cooling down"),
            ("c", "Connection cooling down"),
        )
    ]
    with pytest.raises(HTTPException) as error:
        routing.check_exclusions(
            rows, {("b", "m"): 12, ("c", ""): 3}, {}, {}, 0, catalogs=[{"m"}]
        )
    assert error.value.status_code == 503
    assert error.value.detail == "provider_cooling_down"
    assert error.value.headers == {"Retry-After": "3"}


@pytest.mark.parametrize(
    ("batch", "failed", "effort", "cooling", "busy", "reason"),
    [
        (True, True, True, True, True, "Batch unsupported"),
        (False, True, True, True, True, "Already failed"),
        (False, False, True, True, True, "Unsupported reasoning effort"),
        (False, False, False, True, True, "Connection cooling down"),
        (False, False, False, False, True, "Connection busy"),
        (False, False, False, False, False, "Unsupported request"),
    ],
)
def test_candidate_exclusion_priority(batch, failed, effort, cooling, busy, reason):
    from inference.eligibility import CandidateChecks
    from providers import Capabilities

    cfg = config()
    checks = CandidateChecks(
        cfg=cfg,
        active={"a": cfg.providers["a"].concurrency if busy else 0},
        limits={},
        cooling={("a", ""): 10} if cooling else {},
        max_tokens=4096,
        dimensions=(),
        budgeted=False,
        failed_targets={("a", "m")} if failed else set(),
        has_schema=False,
        support_for=lambda *_: Capabilities(protocol="responses", efforts=()),
        batch_supported=(lambda *_: False) if batch else None,
    )
    # A stop sequence is unsupported by the Responses translator.
    options = {**DATA, "stop": ["end"]}
    if effort:
        options["reasoning_effort"] = "high"
    assert checks.blocked("a", "m", options, cfg.aliases["test"]) == reason


async def test_alias_discovery_keeps_evaluator_out_of_answer_sources():
    from unittest.mock import AsyncMock, Mock

    from catalog_sync.discovery import alias_sources

    cfg = config(
        targets=[{"connection": "a", "catalog": True}],
        evaluator={"connection": "b", "model": "review", "criteria": "Be brief"},
    )
    run = Mock(
        alias=cfg.aliases["test"],
        project=cfg.projects["app"],
        classifier_required=False,
        task=None,
        messages=DATA["messages"],
    )
    lookup = AsyncMock(side_effect={"a": {"answer"}, "b": {"review"}}.get)
    sources = await alias_sources(cfg, run, lookup, None, preview=False)
    assert sources.names == ["a"]
    assert sources.catalogs == {"a": {"answer"}, "b": {"review"}}


async def test_alias_catalogs_share_lookup_and_check_both_auxiliary_models():
    from unittest.mock import AsyncMock

    from catalog_sync.discovery import alias_catalogs
    from config.settings import DecisionModel, Evaluator
    from fastapi import HTTPException

    lookup = AsyncMock(return_value={"classify"})
    decision = DecisionModel(connection="a", model="classify")
    evaluator = Evaluator(connection="a", model="review", criteria="Be brief")
    for preview, status, detail in (
        (True, 400, "auxiliary_model_unavailable"),
        (False, 503, "evaluator_unavailable"),
    ):
        lookup.reset_mock()
        with pytest.raises(HTTPException) as error:
            await alias_catalogs(
                ["a"], lookup, decision=decision, evaluator=evaluator, preview=preview
            )
        lookup.assert_awaited_once_with("a")
        assert (error.value.status_code, error.value.detail) == (status, detail)


async def test_reranking_refreshes_quota_and_enforced_rules(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from costs import budgets

    report = Mock()
    report.model_dump.side_effect = [{"remaining": 1}, {"remaining": 0}]
    account = SimpleNamespace(name="a", refresh=AsyncMock(), usage_report=report)
    pool = SimpleNamespace(accounts=[account])
    meter = SimpleNamespace(enforced=True)
    run = Mock()
    snapshots = routing.Snapshots()
    snapshots.get = AsyncMock(side_effect=lambda meter, names, quotas: quotas)
    rules = AsyncMock(side_effect=[[], ["exhausted"]])
    monkeypatch.setattr(budgets, "restrictions", rules)
    args = (run, meter, ["a"], {"a": account}, pool)
    assert await snapshots.for_ranking(*args) == ({"a": {"remaining": 1}}, [])
    assert await snapshots.for_ranking(*args) == (
        {"a": {"remaining": 0}},
        ["exhausted"],
    )
    assert account.refresh.await_count == 2
    assert rules.await_count == 2


@pytest.mark.parametrize("cached", [False, True])
async def test_ranking_refreshes_only_after_new_classification(cached):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from inference.completions import _rank_candidates

    run = SimpleNamespace(
        assessment="routine" if cached else None,
        answer_calls=1,
        budget_error=Mock(return_value=None),
    )
    refresh = AsyncMock(side_effect=[("initial", []), ("updated", ["limit"])])
    rank = AsyncMock(return_value=[SimpleNamespace(status="selected")])
    classify = AsyncMock(return_value="routine")
    _, details = await _rank_candidates(run, rank, refresh, classify=classify)
    assert details == ("initial" if cached else "updated")
    assert refresh.await_count == (1 if cached else 2)
    rank.assert_awaited_with(details, [] if cached else ["limit"], "routine")
    run.budget_error.assert_called_once_with(calls_needed=1)


async def test_pinned_candidate_skips_rotation_and_uses_its_own_metadata(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from inference import affinity, alias_graph

    first = routing.Candidate(connection="a", target="a", model="m", status="selected")
    pinned = first.model_copy(
        update={"connection": "b", "target": "b", "status": "eligible"}
    )
    run = SimpleNamespace(pinned=affinity.target(pinned), attempted=set())
    rotate = AsyncMock()
    monkeypatch.setattr(alias_graph, "rotate", rotate)
    details = {"b": {"insights": {"m": {"quality": 42}}}}
    selected = await routing.select_candidate(
        run, None, None, None, [first, pinned], details
    )
    assert selected is pinned
    assert run.answer_info == {"quality": 42}
    assert run.skip_reason is None
    rotate.assert_not_awaited()


async def test_admission_prepares_scope_and_reuses_locked_policy(storage, monkeypatch):
    from costs import journal
    from identity.token_policy import Meter
    from test_alias_execution import DIRECT, make, provider

    await seed(storage, Policy(rpm=1))
    events = []
    scope = journal.scope
    authorize = Meter.authorized
    validate = Policy.model_validate

    def record_scope(meter):
        events.append("scope")
        return scope(meter)

    async def record_authorization(self, session, **kwargs):
        events.append("authorize")
        return await authorize(self, session, **kwargs)

    def record_validation(raw):
        if "authorize" in events:
            events.append("validate")
        return validate(raw)

    monkeypatch.setattr(journal, "scope", record_scope)
    monkeypatch.setattr(Meter, "authorized", record_authorization)
    monkeypatch.setattr(Policy, "model_validate", record_validation)
    with TestClient(make(storage, provider([])), headers=AUTH) as client:
        assert client.post(CHAT, json=DIRECT).status_code == 200
    assert events == ["scope", "authorize", "validate"]


@pytest.mark.parametrize("read", [True, False])
async def test_authorization_skips_activity_and_rechecks_policy(storage, read):
    from identity.token_policy import Meter
    from sqlalchemy import inspect

    await seed(storage, Policy(rpm=10000))
    digest = db.digest("air_test")
    async with AsyncSession(storage) as session, session.begin():
        token = await session.get(db.ApiToken, digest)
        token.activity = {"requests": 10000}
        workspace = await session.get(db.Workspace, "local")
        meter = Meter(storage, token, workspace.revision)

    async with AsyncSession(storage) as session:
        grant, error = await meter.authorized(session, read=read)
        assert error is None
        assert "activity" in inspect(grant[0]).unloaded

    async with AsyncSession(storage) as session, session.begin():
        grant, error = await meter.authorized(session, admission=True)
        assert error is None
        token, _, _ = grant
        assert token.activity["requests"] == 10000
        token.policy = Policy(paused=True).model_dump()

    assert await meter.recheck() == "invalid_api_key"


def test_shared_root_options_keep_effort_and_grants_local(monkeypatch):
    cfg = config(
        strategy="failover",
        targets=[
            {"connection": "a", "model": "m"},
            {"connection": "a", "model": "m", "reasoning_effort": "high"},
            {"connection": "b", "model": "m"},
        ],
        max_output_tokens=32,
    )
    applied = []
    original = routing.policies.apply

    def observe(alias, *args, **kwargs):
        applied.append(alias.reasoning_effort)
        return original(alias, *args, **kwargs)

    monkeypatch.setattr(routing.policies, "apply", observe)
    rows = scores(cfg, project=cfg.projects["app"], disabled={"b": {"m"}})
    assert applied == [None, "high"]
    assert [(row.connection, row.reasoning_effort) for row in rows] == [
        ("a", None),
        ("a", "high"),
        ("b", None),
    ]
    assert rows[-1].reason == "Model disabled"
    assert "reasoning_effort" not in DATA
    assert "max_tokens" not in DATA
    scores(cfg, project=cfg.projects["app"])
    assert applied == [None, "high", None, "high"]


def test_quota_retry_waits_for_last_blocking_window(monkeypatch):
    monkeypatch.setattr(routing.time, "time", lambda: 1000)
    report = {
        "model": "m",
        "windows": [
            {"used_percent": 90, "resets_at": 1050},
            {"remaining": 1, "limit": 10, "resets_at": 1080},
            {"remaining": 2, "limit": 10, "resets_at": 1100},
            {"used_percent": 100, "resets_at": 990},
        ],
    }
    assert routing.quota_retry_after(report, "m", 10, reset=1030) == 80
    assert routing.quota_retry_after(report, "m", 10, reset=1120) == 120
    assert routing.quota_retry_after(report, "other", 10) == 20


def test_media_estimate_reserves_per_attachment_without_counting_base64():
    text = {"messages": [{"role": "user", "content": "describe"}], "image": {}}
    image = {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64," + "a" * 5000},
    }
    parts = [{"type": "text", "text": "describe"}, image, image]
    request = {
        "messages": [{"role": "user", "content": parts}],
        "image": {"mask": "mask"},
    }
    assert routing.input_estimate(request) == routing.input_estimate(text) + 3 * 4096
    assert request["messages"][0]["content"] == parts
    assert request["image"]["mask"] == "mask"
