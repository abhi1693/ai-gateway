"""Exercise the public alias contract against a disposable PostgreSQL workspace."""

import asyncio
import gc
import json
import weakref
from collections import Counter
from types import SimpleNamespace

import alias_graph
import analytics
import database as db
import httpx
import pytest
from alembic import command
from costs.models import CostCall
from fastapi.testclient import TestClient
from pydantic import ValidationError
from settings import Alias, Settings
from sqlalchemy import text
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from test_alias_execution import AUTH, CHAT, DATA, PREVIEW, TRACE, make, provider, seed
from token_policy import Policy

A = {"connection": "a", "model": "m"}
B = {"connection": "b", "model": "m"}
NORMAL = {"strategy": "round_robin", "targets": [A, B]}
ROOT = {"targets": [{"alias": "workers"}]}
INTERNAL = {**NORMAL, "published": False}


async def setup(storage, aliases, policy=None):
    revision = await seed(storage, policy or Policy())
    async with AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.config = {**ws.config, "aliases": aliases}
        db.configuration(ws)
    return revision


def chat(client, model="test", **opts):
    result = client.post(CHAT, headers=TRACE, json={**DATA, "model": model, **opts})
    assert result.is_success, result.text
    return result.json()


def recorder(names, *results):
    respond = provider([], *results)

    def handler(req):
        if req.method == "POST":
            names.append((req.url.host[0], json.loads(req.content)["model"]))
        return respond(req)

    return handler


async def test_model_identity_and_alias_discovery(storage):
    await setup(
        storage,
        {
            "test": ROOT,
            "workers": INTERNAL,
            "off": {**NORMAL, "enabled": False},
            "a": {"targets": [B]},
        },
    )
    calls = []
    reply = provider(calls)

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "m"}, {"id": "vendor/collection/v1"}]}
            )
        return reply(req)

    with TestClient(make(storage, send)) as client:
        result = client.get("/v1/models", headers=AUTH)
        entries = {model["id"]: model for model in result.json()["data"]}
        assert {k: v["is_alias"] for k, v in entries.items()} == {
            "test": True,
            "a": True,
            "a/m": False,
            "b/m": False,
            "a/vendor/collection/v1": False,
            "b/vendor/collection/v1": False,
        }
        assert entries["test"]["owned_by"] == "router"
        assert entries["a/m"]["owned_by"] == "a"
        for name, is_alias in (("test", True), ("a/vendor/collection/v1", False)):
            options = client.options(CHAT, params={"model": name}, headers=AUTH)
            assert options.json()["is_alias"] is is_alias
            preview = client.post(PREVIEW, headers=AUTH, json={**DATA, "model": name})
            assert preview.json()["valid"]
            assert preview.json()["is_alias"] is is_alias
        for invalid in (
            "workers",
            "off",
            "provider/a/m",
            "route/test",
            "pool/workers/m",
            "/a/m",
            "a/",
        ):
            bad = client.post(CHAT, headers=AUTH, json={**DATA, "model": invalid})
            assert bad.status_code in {400, 403, 404}, (invalid, bad.text)
        assert (
            client.post(
                CHAT, headers={**AUTH, "X-AI-Provider": "a"}, json=DATA
            ).status_code
            == 400
        )
        assert not calls
        assert chat(client, "a/vendor/collection/v1")["model"] == "vendor/collection/v1"
        assert chat(client, "a")["model"] == "a"
        routed = chat(client)
        assert routed["model"] == routed["routing"]["requested"] == "test"
        assert routed["routing"]["attempts"][0]["model"] == "m"
        assert [c["model"] for c in calls] == ["vendor/collection/v1", "m", "m"]


async def test_nested_permissions_and_grants(storage):
    policy = Policy(aliases=["test"], connections=["provider/b"], models=["m"])
    await setup(
        storage,
        {
            "test": ROOT,
            "workers": {**INTERNAL, "streaming": False, "web_search": "deny"},
            "unrelated": NORMAL,
        },
        policy,
    )
    calls = []
    with TestClient(make(storage, recorder(calls))) as client:
        discovered = client.get("/v1/models", headers=AUTH).json()["data"]
        assert [m["id"] for m in discovered] == ["test"]
        detail = client.get("/v1/models/test", headers=AUTH)
        assert detail.is_success
        assert "workers" not in detail.text
        (capability,) = detail.json()["capabilities"]
        assert "pricing" not in capability
        assert detail.json()["pricing"] == {
            "prompt": "0.000002",
            "completion": "0.000002",
        }
        assert capability["streaming"] is False
        assert capability["web_search"] is False
        assert client.get("/v1/models/workers", headers=AUTH).status_code == 404
        variants = client.options(CHAT, params={"model": "test"}, headers=AUTH).json()[
            "variants"
        ]
        assert len(variants) == 1
        assert variants[0]["candidates"] == 1
        assert not {"stream", "web_search_options"} & set(variants[0]["parameters"])
        for body in (
            {"model": "a/m"},
            {"model": "b/m"},
            {"model": "unrelated"},
            {"model": "workers"},
            {"stream": True},
            {"web_search_options": {}},
        ):
            rejected = client.post(CHAT, headers=AUTH, json={**DATA, **body})
            assert rejected.status_code in {403, 404, 503}, (body, rejected.text)
        assert not calls
        result = chat(client)
        assert result["model"] == "test"
        assert calls == [("b", "m")]
    report = await analytics.report(storage, "local", "workers", 1)
    assert report.metrics.requests == 0
    assert [r.requested for r in report.recent] == ["test"]
    assert not (await analytics.report(storage, "local", "unrelated", 1)).recent
    async with AsyncSession(storage) as s:
        call = (await s.exec(select(CostCall))).one()
        assert call.alias == "test"
        assert call.alias_path == ["test", "workers"]


@pytest.mark.parametrize("weights", [(1, 1), (7, 3)])
async def test_nested_rotation_uses_shared_postgres_cursor(storage, weights):
    child = {
        "strategy": "round_robin" if weights[0] == 1 else "weighted_round_robin",
        "published": False,
        "targets": [{**A, "weight": weights[0]}, {**B, "weight": weights[1]}],
    }
    await setup(storage, {"workers": child, "test": ROOT})
    calls = []
    handler = recorder(calls)
    with (
        TestClient(make(storage, handler)) as one,
        TestClient(make(storage, handler)) as two,
    ):
        for i in range(sum(weights) * 2):
            assert one.get("/v1/models", headers=AUTH).is_success
            assert two.options(CHAT, params={"model": "test"}, headers=AUTH).is_success
            assert one.post(PREVIEW, headers=AUTH, json=DATA).json()["valid"]
            if i == 0:
                async with AsyncSession(storage) as s:
                    assert await s.get(db.AliasRotation, ("local", "workers")) is None
            result = chat((one, two)[i % 2])
            assert result["model"] == "test"
            assert len(calls) == i + 1
    assert Counter(calls) == {("a", "m"): 2 * weights[0], ("b", "m"): 2 * weights[1]}
    if weights == (1, 1):
        assert calls == [("a", "m"), ("b", "m")] * 2


async def test_concurrent_round_robin(storage):
    await setup(storage, {"test": NORMAL})
    calls = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, recorder(calls))),
        base_url="https://local",
        headers=AUTH,
    ) as client:
        for _ in range(3):
            results = await asyncio.gather(
                *(client.post(CHAT, json=DATA) for _ in range(4))
            )
            assert all(res.is_success for res in results), [r.text for r in results]
    assert Counter(calls) == {("a", "m"): 6, ("b", "m"): 6}


async def test_primary_precedes_weighted_fallbacks(storage):
    item = {
        "strategy": "failover",
        "targets": [{"connection": "a", "model": "n"}, {**A, "weight": 3}, B],
    }
    rev = await setup(storage, {"test": item})
    calls = []
    with TestClient(make(storage, recorder(calls))) as client:
        for _ in range(2):
            chat(client)
        assert calls == [("a", "n")] * 2
        await db.mutate(
            storage,
            "local",
            "update_alias",
            name="test",
            revision=rev,
            alias=Alias.model_validate(
                {
                    **item,
                    "targets": [
                        {**item["targets"][0], "enabled": False},
                        *item["targets"][1:],
                    ],
                }
            ),
        )
        for _ in range(8):
            chat(client)
    assert Counter(calls[2:]) == {("a", "m"): 6, ("b", "m"): 2}


@pytest.mark.parametrize(
    ("status", "enabled", "recovered"),
    [(429, True, True), (429, False, False), (503, True, True), (400, True, False)],
)
async def test_retry_on_rate_limit_or_server_error(storage, status, enabled, recovered):
    await setup(
        storage,
        {
            "test": {
                "strategy": "failover",
                "targets": [A, B],
                "retry_rate_limits": enabled,
            }
        },
    )
    calls = []
    with TestClient(
        make(
            storage,
            recorder(
                calls,
                httpx.Response(status, json={"error": {"message": "rejected"}}),
                "recovered",
            ),
        )
    ) as client:
        result = client.post(CHAT, headers=TRACE, json=DATA)
        assert result.is_success is recovered, result.text
        if recovered:
            assert calls == [("a", "m"), ("b", "m")]
            routing_data = result.json()["routing"]
            assert routing_data["retries"] == 1
            assert len(routing_data["attempts"]) == 2
            assert result.json()["model"] == "test"
        else:
            assert calls == [("a", "m")]


async def test_alias_name_is_stable_across_stream_and_usage_frames(storage):
    await setup(storage, {"test": ROOT, "workers": INTERNAL})

    def stream(req):
        if req.method == "GET":
            return provider([])(req)
        assert json.loads(req.content)["model"] == "m"
        frames = [
            {
                "model": "m",
                "choices": [
                    {"index": 0, "delta": {"content": "ok"}, "finish_reason": None}
                ],
            },
            {
                "model": "m",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
            {
                "model": "m",
                "choices": [],
                "usage": {
                    "prompt_tokens": 2,
                    "completion_tokens": 1,
                    "total_tokens": 3,
                },
            },
        ]
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="".join("data: " + json.dumps(f) + "\n\n" for f in frames)
            + "data: [DONE]\n\n",
        )

    with TestClient(make(storage, stream)) as client:
        result = client.post(
            CHAT,
            headers=AUTH,
            json={**DATA, "stream": True, "stream_options": {"include_usage": True}},
        )
        assert result.is_success, result.text
        frames = [
            json.loads(x[6:])
            for x in result.text.splitlines()
            if x.startswith("data: {")
        ]
        assert len(frames) == 3
        assert all(f["model"] == "test" for f in frames)
        assert frames[-1]["usage"]["total_tokens"] == 3


@pytest.mark.parametrize(
    "aliases",
    [
        {"workers": ROOT},
        {"test": ROOT},
        {
            "test": ROOT,
            "workers": {
                "targets": [{"alias": "test", "enabled": False}],
                "enabled": False,
            },
        },
        {
            "test": {**ROOT, "web_search": "deny"},
            "workers": {**NORMAL, "web_search": "enable"},
        },
        {
            "test": {**ROOT, "output_schema": {"type": "integer"}},
            "workers": {**NORMAL, "output_schema": {"type": "string"}},
        },
        {
            "test": {"targets": [{"alias": "workers", "model": "unavailable"}]},
            "workers": NORMAL,
        },
        {"test": {"strategy": "direct", "targets": [A, B]}},
        {"test": {"strategy": "failover", "targets": [A, A]}},
        {"test": {"strategy": "round_robin", "targets": [{**A, "weight": 2}, B]}},
        {
            "test": {
                "strategy": "weighted_round_robin",
                "targets": [{**A, "weight": 0}, B],
            }
        },
        {"test": {"strategy": "failover", "targets": [{**A, "weight": 2}, B]}},
        {
            "test": {
                "targets": [{"connection": "a", "alias": "workers", "model": "m"}]
            },
            "workers": NORMAL,
        },
        {
            **{
                f"level{i}": {"targets": [{"alias": f"level{i + 1}"}]} for i in range(4)
            },
            "level4": NORMAL,
        },
    ],
)
def test_reject_invalid_graphs(aliases):
    with pytest.raises(ValidationError):
        Settings(
            aliases=aliases,
            projects={"app": {"providers": ["a", "b"]}},
            providers={
                name: {"provider_id": "groq", "base_url": f"https://{name}.example/v1"}
                for name in ["a", "b"]
            },
        )


async def test_upgrade_029_preserves_grants_and_bucket_charges(empty_database):
    def before(connection):
        migration = db.migration_config()
        migration.attributes["connection"] = connection
        command.upgrade(migration, "029")

    # A group and a saved policy may already have the same name. A policy grant
    # must never turn into a broader grant to the converted group.
    previous = {
        "pools": ["shared"],
        "strategy": "strict",
        "steps": [{"model": "m"}, {"model": "n"}],
    }
    config = {
        "projects": {"app": {"providers": ["a", "b"]}},
        "accounts": {},
        "providers": {
            name: {"provider_id": "groq", "base_url": f"https://{name}.example/v1"}
            for name in ("a", "b")
        },
        "pools": {"shared": ["a", "b"]},
        "pool_features": {"shared": {"web_search": False, "image_editing": False}},
        "routes": {"shared": previous},
    }
    async with empty_database.begin() as conn:
        await conn.run_sync(before)
        await conn.execute(
            text("""
            INSERT INTO workspace (id,identity,registered_at,revision,config,rules,credentials)
            VALUES ('local','owner',42,9,CAST(:config AS json),'{}','{}')"""),
            {"config": json.dumps(config)},
        )
        await conn.execute(
            text(
                """
            INSERT INTO apitoken (digest,id,owner,issued_to,label,project,created,policy)
            VALUES ('digest','original','local','owner','before','app',42,CAST(:policy AS json))"""
            ),
            {
                "policy": json.dumps(
                    {
                        "routes": ["shared"],
                        "models": ["m"],
                        "connections": ["provider/b"],
                    }
                )
            },
        )
        await conn.execute(
            text("""
            INSERT INTO routeversion(owner,name,revision,created,data)
            VALUES ('local','shared',8,42,CAST(:old AS json))"""),
            {"old": json.dumps(previous)},
        )
        await conn.execute(text("""
            INSERT INTO costcall (id,owner,trace_id,ordinal,role,created,token_id,channel,model,
            operation,route,pool,source,state,usd,details)
            VALUES ('call','local','trace',1,'answer',42,'original','api','m','chat','shared','shared','api','priced',1.25,'{}');
            INSERT INTO costbudget(id,identity,owner,scope,subject,period,mode,limit_usd)
            VALUES ('b1','owner','local','pool','shared','month','enforce',5),
              ('b2','owner','local','route','shared','month','enforce',5);
            INSERT INTO costperiod (budget_id,start,spent,reserved,unresolved) VALUES ('b1',0,1.25,0,0),('b2',0,1.25,0,0);
        """))
    await db.bootstrap(empty_database)
    await db.bootstrap(empty_database)
    async with AsyncSession(empty_database) as s:
        row = await s.get(db.Workspace, "local")
        assert row.revision == 10
        cfg = db.configuration(row)
        policy = Policy.model_validate((await s.get(db.ApiToken, "digest")).policy)
        assert policy.aliases == ["shared"]
        assert policy.connections == ["provider/b"]
        assert policy.models == ["m"]
        policy.validate_access(cfg, "app")
        assert set(cfg.aliases) == {"shared", "shared-1"}
        child = cfg.aliases["shared-1"]
        assert child.strategy == "round_robin"
        assert not child.published
        assert child.web_search == "deny"
        assert not child.image_editing
        root = cfg.aliases["shared"]
        assert root.strategy == "failover"
        assert root.require_primary
        assert not root.retry_rate_limits
        assert [(t.alias, t.model) for t in root.targets] == [
            ("shared-1", "m"),
            ("shared-1", "n"),
        ]
        assert (
            Alias.model_validate(
                (await s.get(db.AliasVersion, ("local", "shared", 8))).data
            )
            == root
        )
        call = await s.get(CostCall, "call")
        assert call.alias == "shared"
        assert call.alias_path == ["shared", "shared-1"]
        assert call.usd == 1.25
        assert (
            (
                await s.exec(
                    text(
                        """SELECT b.subject,p.spent FROM costbudget b JOIN costperiod p ON p.budget_id=b.id
            WHERE b.scope='alias' ORDER BY b.subject"""
                    )
                )
            ).all()
            == [("shared", 1.25), ("shared-1", 1.25)]
        )


async def test_invalid_alias_edit_rolls_back_history_and_revision(storage):
    rev = await setup(storage, {"test": NORMAL})
    with pytest.raises(ValidationError):
        await db.mutate(
            storage,
            "local",
            "update_alias",
            name="test",
            revision=rev,
            alias=Alias(targets=[{"alias": "missing"}]),
        )
    async with AsyncSession(storage) as session:
        workspace = await session.get(db.Workspace, "local")
        assert workspace.revision == rev
        assert workspace.config["aliases"]["test"] == NORMAL
        assert not (await session.exec(select(db.AliasVersion))).all()


async def test_delete_alias_clears_history_and_rotation(storage):
    rev = await setup(storage, {"test": NORMAL})
    await db.mutate(
        storage,
        "local",
        "update_alias",
        name="test",
        revision=rev,
        alias=Alias(targets=[B]),
    )
    async with AsyncSession(storage) as session, session.begin():
        assert await session.get(db.AliasVersion, ("local", "test", rev))
        assert await session.get(db.AliasVersion, ("local", "test", rev + 1))
        session.add(
            db.AliasRotation(owner="local", name="test", fingerprint="old", scores={})
        )
    await db.mutate(storage, "local", "delete_alias", name="test", revision=rev + 1)
    async with AsyncSession(storage) as session:
        assert await session.get(db.AliasRotation, ("local", "test")) is None
        assert not (await session.exec(select(db.AliasVersion))).all()


async def test_child_edit_is_reflected_in_policy_history(storage):
    rev = await setup(storage, {"test": ROOT, "workers": INTERNAL})
    initial = await analytics.report(storage, "local", "test", 7)
    with TestClient(make(storage, provider([]))) as client:
        assert chat(client)["routing"]["policy_id"] == initial.policy_id
        await db.mutate(
            storage,
            "local",
            "update_alias",
            name="workers",
            revision=rev,
            alias=Alias(targets=[B], published=False),
        )
        updated = await analytics.report(storage, "local", "test", 7)
        assert updated.policy_id != initial.policy_id
        assert updated.metrics.requests == 0
        assert updated.recent[0].policy_id == initial.policy_id
        assert chat(client)["routing"]["policy_id"] == updated.policy_id
        with pytest.raises(db.ConnectionConflict):
            await db.mutate(
                storage, "local", "delete_alias", name="workers", revision=rev + 1
            )
        assert chat(client)["routing"]["policy_id"] == updated.policy_id


async def test_child_budget_excludes_only_its_branch(storage):
    from test_costs import budget

    await setup(
        storage,
        {
            "test": {"strategy": "failover", "targets": [{"alias": "child"}, B]},
            "child": {"published": False, "targets": [A]},
        },
    )
    async with AsyncSession(storage) as s, s.begin():
        s.add(budget("0.00000001", scope="alias", subject="child", owner="local"))
    calls = []
    with TestClient(make(storage, recorder(calls))) as client:
        dry = client.post(PREVIEW, headers=AUTH, json=DATA)
        assert dry.json()["eligible_candidates"] == 1
        assert not calls
        result = chat(client)
        assert result["routing"]["attempts"][0]["alias_path"] == ["test"]
        assert calls == [("b", "m")]
        async with AsyncSession(storage) as s, s.begin():
            s.add(budget("0.00000001", scope="alias", subject="test", owner="local"))
        rejected = client.post(CHAT, headers=AUTH, json=DATA)
        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "cost_budget_exhausted"
        assert calls == [("b", "m")]


async def test_alias_rotation_advances_only_for_selected_nested_branch(storage):
    rev = await setup(
        storage,
        {
            "test": {
                "strategy": "failover",
                "targets": [{"connection": "b", "model": "n"}, {"alias": "workers"}],
            },
            "workers": INTERNAL,
        },
    )
    calls = []
    with TestClient(make(storage, recorder(calls))) as client:
        chat(client)
        async with AsyncSession(storage) as s:
            assert (await s.exec(select(db.AliasRotation))).all() == []
        await db.mutate(
            storage,
            "local",
            "update_alias",
            name="test",
            revision=rev,
            alias=Alias.model_validate(ROOT),
        )
        chat(client)
        assert calls == [("b", "n"), ("a", "m")]


async def test_child_output_limit_tightens_the_default_but_respects_explicit_limit(
    storage,
):
    await setup(
        storage,
        {
            "test": {
                "strategy": "failover",
                "targets": [{"alias": "small"}, B],
                "max_output_tokens": 100,
            },
            "small": {"targets": [A], "max_output_tokens": 10},
        },
    )
    calls = []
    with TestClient(make(storage, provider(calls))) as client:
        result = chat(client)
        assert result["routing"]["attempts"][0]["alias_path"] == ["test", "small"]
        assert calls[-1]["max_tokens"] == 10
        result = chat(client, max_tokens=20)
        assert result["routing"]["attempts"][0]["alias_path"] == ["test"]
        assert calls[-1]["max_tokens"] == 20
        assert (
            client.post(
                CHAT, headers=AUTH, json={**DATA, "max_tokens": 101}
            ).status_code
            == 400
        )
        assert len(calls) == 2


async def test_child_deadline_only_applies_if_selected(storage):
    await setup(
        storage,
        {
            "test": {"strategy": "failover", "targets": [A, {"alias": "short"}]},
            "timed": {"targets": [{"alias": "short"}]},
            "short": {"targets": [B], "deadline_ms": 250},
        },
    )
    calls = []

    async def delayed(req):
        if req.method == "POST":
            await asyncio.sleep(0.5)
        return provider(calls)(req)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, delayed)),
        base_url="https://local",
        headers=AUTH,
    ) as client:
        assert (await client.post(CHAT, json=DATA)).is_success
        timeout = await client.post(CHAT, json={**DATA, "model": "timed"})
        assert timeout.status_code == 504
        assert timeout.json()["error"]["code"] == "alias_deadline_exceeded"
        assert len(calls) == 1


async def test_child_concurrency_is_shared_across_parents_and_allows_failover(storage):
    await setup(
        storage,
        {
            "test": {"strategy": "failover", "targets": [{"alias": "shared"}, B]},
            "single": {"targets": [{"alias": "shared"}]},
            "shared": {"published": False, "targets": [A], "concurrency": 1},
        },
    )
    busy = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def upstream(req):
        if req.method == "POST":
            calls.append(req.url.host[0])
            if req.url.host.startswith("a"):
                busy.set()
                await asyncio.wait_for(release.wait(), 5)
        return provider([])(req)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, upstream)),
        base_url="https://local",
        headers=TRACE,
    ) as client:
        pending = asyncio.create_task(
            client.post(CHAT, json={**DATA, "model": "single"})
        )
        try:
            await asyncio.wait_for(busy.wait(), 5)
            other = await client.post(CHAT, json=DATA)
            assert other.is_success, other.text
            assert calls == ["a", "b"]
            assert other.json()["routing"]["attempts"][-1]["alias_path"] == ["test"]
        finally:
            release.set()
            assert (await pending).is_success
        again = await client.post(CHAT, json=DATA)
        assert again.is_success
        assert calls == ["a", "b", "a"]


async def test_child_schema_is_checked_in_preflight_before_provider_call(storage):
    await setup(
        storage,
        {
            "test": ROOT,
            "workers": {**INTERNAL, "validate_output": True},
        },
    )
    body = {
        **DATA,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "remote",
                "schema": {"$ref": "https://example.invalid/schema"},
            },
        },
    }
    calls = []
    with TestClient(make(storage, provider(calls))) as client:
        preview = client.post(PREVIEW, headers=AUTH, json=body)
        report = preview.json()
        assert not report["valid"]
        assert report["error"] == "unsupported_validation_schema"
        assert report["validation"]["supported"] is False
        assert report["validation"]["required"]
        failed = client.post(CHAT, headers=AUTH, json=body)
        assert failed.status_code == 400
        assert failed.json()["error"]["code"] == "unsupported_validation_schema"
        assert not calls


def test_alias_traversal_releases_graph_without_cyclic_gc():
    def expand():
        aliases = {"root": Alias(**ROOT), "workers": Alias(**INTERNAL)}
        alias_graph.validate(aliases)
        cfg = SimpleNamespace(aliases=aliases)
        assert len(alias_graph.leaves(cfg, aliases["root"])) == 2
        return weakref.ref(aliases["workers"])

    enabled = gc.isenabled()
    gc.disable()
    try:
        child = expand()
        assert child() is None
    finally:
        if enabled:
            gc.enable()
