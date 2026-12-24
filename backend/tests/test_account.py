"""Account boundaries, workspace ownership and lifecycle against real PostgreSQL."""

import time
from concurrent.futures import ThreadPoolExecutor

import database as db
from alembic import command
from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession
from test_workspace import ISSUER, ORIGIN, PROVIDER, IdP, app

ROOT = "/api/account/workspaces"
SCOPE = "X-Workspace-ID"


def account(c):
    response = c.get("/api/account")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def headers(c):
    return {"origin": ORIGIN, "X-CSRF-Token": account(c)["csrf_token"]}


def create(c, name="Development"):
    response = c.post(
        ROOT,
        headers=headers(c),
        json={"name": name, "description": "  Private experiments  "},
    )
    assert response.status_code == 201, response.text
    return response.json()


def remove(c, workspace, **changes):
    return c.request(
        "DELETE",
        ROOT + "/" + workspace["id"],
        headers=headers(c),
        json={"name": workspace["name"], "version": workspace["version"], **changes},
    )


def test_account_crud_default_and_login(storage):
    idp = IdP()
    with app(storage, idp) as c:
        assert c.get("/api/account").status_code == 401
        idp.login(c, "member", register=True)
        (first,) = account(c)["workspaces"]
        assert first["name"] == "Default workspace"
        assert first["is_default"]
        assert not first["description"]
        assert c.post(ROOT, json={"name": "Unsafe"}).status_code == 403
        for invalid in ("  ", "a\nb", "x" * 81, "a\u0000b"):
            assert (
                c.post(ROOT, headers=headers(c), json={"name": invalid}).status_code
                == 422
            )
        assert (
            c.post(
                ROOT, headers=headers(c), json={"name": "x", "description": "x" * 501}
            ).status_code
            == 422
        )
        second = create(c, "  Development  ")
        assert second["name"] == "Development"
        assert not second["is_default"]
        assert second["description"] == "Private experiments"
        assert second["id"] != first["id"]
        assert (
            c.post(
                ROOT, headers=headers(c), json={"name": "Development".upper()}
            ).status_code
            == 409
        )
        url = ROOT + "/" + second["id"]
        edit = {"name": "Preview", "description": "", "version": second["version"]}
        bad_id = ROOT + "/invalid"
        assert c.put(bad_id, headers=headers(c), json=edit).status_code == 422
        assert (
            c.put(
                bad_id + "/default", headers=headers(c), json={"version": 1}
            ).status_code
            == 422
        )
        assert remove(c, {**second, "id": "invalid"}).status_code == 422
        assert (
            c.put(
                url, headers=headers(c), json={**edit, "name": first["name"]}
            ).status_code
            == 409
        )
        changed = c.put(url, headers=headers(c), json=edit)
        assert changed.status_code == 200
        assert changed.json()["name"] == "Preview"
        assert not changed.json()["description"]
        assert c.put(url, headers=headers(c), json=edit).status_code == 409
        assert remove(c, second).status_code == 409
        assert remove(c, first).status_code == 409
        assert (
            c.put(
                url + "/default",
                headers=headers(c),
                json={"version": changed.json()["version"]},
            ).status_code
            == 200
        )
        idp.login(c, "member")
        active, old = account(c)["workspaces"]
        assert active["id"] == second["id"]
        assert active["is_default"]
        assert not old["is_default"]
        assert remove(c, old, name="incorrect").status_code == 409
        assert remove(c, old).status_code == 204
        assert [w["id"] for w in account(c)["workspaces"]] == [active["id"]]
        assert remove(c, active).status_code == 409


def test_account_two_tabs_token_isolation_and_deletion(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "alice", register=True)
        one = account(c)["workspaces"][0]
        two = create(c)
        c.headers.pop(SCOPE, None)
        assert c.get("/api/workspace").status_code == 400
        assert (
            c.get(
                "/api/workspace", headers=[(SCOPE, one["id"]), (SCOPE, two["id"])]
            ).status_code
            == 400
        )
        secrets = []
        for item in (two, one):
            h = {**headers(c), SCOPE: item["id"]}
            assert not c.get("/api/workspace", headers=h).json()["providers"]
            assert (
                c.post(
                    "/api/workspace/providers/same",
                    headers=h,
                    json={**PROVIDER, "api_key": "user-secret"},
                ).status_code
                == 200
            )
            result = c.post("/api/workspace/tokens", headers=h, json={"name": "same"})
            assert result.status_code == 200
            secrets.append(result.json())
            assert len(c.get("/api/workspace", headers=h).json()["tokens"]) == 1
        inventory = c.get("/api/account/tokens")
        assert {t["workspace_id"] for t in inventory.json()} == {one["id"], two["id"]}
        assert "digest" not in inventory.text
        assert "user-secret" not in str(account(c))
        for secret in secrets:
            assert secret["token"] not in inventory.text
        assert (
            c.get("/api/workspace", headers={SCOPE: two["id"]}).json()["tokens"][0][
                "id"
            ]
            == secrets[0]["id"]
        )
        idp.login(c, "bob", register=True)
        assert not c.get("/api/account/tokens").json()
        assert [w["name"] for w in account(c)["workspaces"]] == [one["name"]]
        create(c)
        bad = {**headers(c), SCOPE: two["id"]}
        assert c.get("/api/workspace", headers=bad).status_code == 404
        assert (
            c.post("/api/workspace/tokens", headers=bad, json={"name": "x"}).status_code
            == 404
        )
        assert (
            c.put(
                ROOT + "/" + two["id"],
                headers=bad,
                json={"name": "x", "version": two["version"]},
            ).status_code
            == 404
        )
        assert remove(c, two).status_code == 404
        idp.login(c, "alice")
        assert remove(c, two).status_code == 204
        assert c.get("/api/workspace", headers={SCOPE: two["id"]}).status_code == 404
        assert (
            c.get(
                "/v1/models", headers={"authorization": "Bearer " + secrets[0]["token"]}
            ).status_code
            == 401
        )
        assert (
            c.get(
                "/v1/models", headers={"authorization": "Bearer " + secrets[1]["token"]}
            ).status_code
            == 200
        )
        assert len(c.get("/api/account/tokens").json()) == 1


async def test_account_profile_shows_workspace_token_status_without_grants(storage):
    from token_policy import window

    idp = IdP()
    now = int(time.time())
    with app(storage, idp) as c:
        idp.login(c, "member", register=True)
        owner = account(c)["workspaces"][0]["id"]
        cases = {
            "active": ({"models": ["private-model"]}, {}),
            "expired": ({"expires": now - 1}, {}),
            "paused": ({"paused": True}, {}),
            "no_accounts": ({"connections": []}, {}),
            "budget_blocked": (
                {"budget": 30},
                {"month": {"window": window("month", now), "tokens": 30}},
            ),
            "pending": ({"budget": 10}, {"pending": now}),
        }
        async with AsyncSession(storage) as s, s.begin():
            identity = (await s.get(db.Workspace, owner)).identity
            for name, (policy, activity) in cases.items():
                s.add(
                    db.ApiToken(
                        owner=owner,
                        issued_to=identity,
                        digest=db.digest(name),
                        label=name,
                        project="_personal",
                        policy=policy,
                        activity=activity,
                    )
                )
        profile = c.get("/api/account/tokens")
        assert profile.status_code == 200
        assert all(
            key not in profile.text
            for key in ('"policy"', '"digest"', "private-model", '"budget"')
        )
        for tokens in (profile.json(), c.get("/api/workspace").json()["tokens"]):
            assert {t["name"]: t["status"] for t in tokens} == {
                key: key for key in cases
            }


async def test_account_active_requests_prevent_deletion(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "member", register=True)
        item = create(c)
        async with AsyncSession(storage) as s, s.begin():
            s.add(
                db.AdmissionLease(
                    trace_id="a" * 32,
                    owner=item["id"],
                    project="_personal",
                    alias_path=["example"],
                    created=time.time(),
                    expires=time.time() + 300,
                )
            )
        assert remove(c, item).status_code == 409
        async with AsyncSession(storage) as s, s.begin():
            await s.delete(await s.get(db.AdmissionLease, "a" * 32))
            now = time.time()
            s.add(
                db.InferenceJob(
                    id="b" * 32,
                    owner=item["id"],
                    token_id="c" * 32,
                    scope="chat",
                    status="queued",
                    request=b"synthetic",
                    dedupe="synthetic",
                    fingerprint="synthetic",
                    created=now,
                    available=now,
                    deadline=now + 120,
                )
            )
        assert remove(c, item).status_code == 409
        async with AsyncSession(storage) as s, s.begin():
            job = await s.get(db.InferenceJob, "b" * 32)
            job.status, job.ticket, job.lease_until = "running", "ticket", now + 60
        assert remove(c, item).status_code == 409
        async with AsyncSession(storage) as s, s.begin():
            job = await s.get(db.InferenceJob, "b" * 32)
            job.status, job.finished = "cancelled", time.time()
            job.ticket, job.lease_until = None, None
            row = await s.get(db.Workspace, item["id"])
            db.set_account(row, "member")
        assert remove(c, item).status_code == 409
        async with AsyncSession(storage) as s, s.begin():
            row = await s.get(db.Workspace, item["id"])
            row.config = {**row.config, "accounts": {}}
        assert remove(c, item).status_code == 204
        async with AsyncSession(storage) as s:
            assert await s.get(db.InferenceJob, "b" * 32) is None


def test_concurrent_workspace_changes(storage):
    idp = IdP()
    with app(storage, idp) as c, ThreadPoolExecutor(max_workers=2) as workers:
        idp.login(c, "member", register=True)
        h = headers(c)

        def add(name):
            return c.post(ROOT, headers=h, json={"name": name}).status_code

        assert sorted(workers.map(add, ["Studio", "studio"])) == [201, 409]
        create(c, "Research")
        first, *others = account(c)["workspaces"]

        def change(row):
            return c.put(
                ROOT + "/" + row["id"] + "/default",
                headers=h,
                json={"version": row["version"]},
            ).status_code

        assert list(workers.map(change, others)) == [200, 200]
        rows = account(c)["workspaces"]
        assert sum(w["is_default"] for w in rows) == 1
        assert rows[0]["id"] != first["id"]
        assert change(first) == 409


def test_missing_default_during_switch_returns_conflict(storage, monkeypatch):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "member", register=True)
        target = create(c)
        before = account(c)["workspaces"]
        original = db.lock_account

        async def clear_default(session, who):
            await original(session, who)
            current = await session.get(db.Workspace, before[0]["id"])
            current.is_default = False
            await session.flush()

        monkeypatch.setattr(db, "lock_account", clear_default)
        response = c.put(
            ROOT + "/" + target["id"] + "/default",
            headers=headers(c),
            json={"version": target["version"]},
        )
        assert response.status_code == 409
        assert account(c)["workspaces"] == before


def test_deleted_between_authorization_and_data_load(storage, monkeypatch):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "member", register=True)
        item = create(c)
        original = db.mutate

        async def remove_before_load(engine, owner, *args, **kwargs):
            async with AsyncSession(engine) as s, s.begin():
                await s.delete(await s.get(db.Workspace, owner))
            return await original(engine, owner, *args, **kwargs)

        monkeypatch.setattr(db, "mutate", remove_before_load)
        assert c.get("/api/workspace", headers={SCOPE: item["id"]}).status_code == 404
        assert len(account(c)["workspaces"]) == 1


async def test_account_upgrade_preserves_registered_owner_and_secret(empty_database):
    def before(connection):
        migration = db.migration_config()
        migration.attributes["connection"] = connection
        command.upgrade(migration, "019")

    who = db.identity(ISSUER, "existing")
    owner = "a" * 32
    async with empty_database.begin() as conn:
        await conn.run_sync(before)
        await conn.execute(
            text(
                """INSERT INTO workspace (id,identity,registered_at,revision,config,rules,credentials)
            VALUES (:id,:who,42,7,'{"providers":{},"accounts":{},"projects":{}}','{}','{}')"""
            ),
            {"who": who, "id": owner},
        )
        await conn.execute(
            text(
                """INSERT INTO apitoken (digest,id,owner,issued_to,label,project,created) VALUES ('digest','existing',:id,:who,'before','_personal',42)"""
            ),
            {"id": owner, "who": who},
        )
    await db.bootstrap(empty_database)
    with app(empty_database, idp := IdP()) as c:
        idp.login(c, "existing")
        (first,) = account(c)["workspaces"]
        assert first["is_default"]
        assert first["id"] == owner
        assert first["token_count"] == 1
        assert c.get("/api/workspace", headers={SCOPE: owner}).json()["revision"] == 8
        assert c.get("/api/account/tokens").json()[0]["name"] == "before"
        create(c)


async def test_account_activity_logs_scope_rollups_and_cursor(storage):
    import rollups

    idp = IdP()
    now = time.time()
    with app(storage, idp) as c:
        idp.login(c, "member", register=True)
        a = account(c)["workspaces"][0]["id"]
        b = create(c)["id"]

        async def journal(
            owner, model, index, hours, cost=None, evaluation=False, *, details=True
        ):
            tid = f"{index:032x}"
            item = {
                "dispatched": True,
                "model": model,
                "tokens": 100,
                "usage": (
                    {
                        "prompt_tokens": 80,
                        "completion_tokens": 20,
                        "prompt_tokens_details": {"cached_tokens": 30},
                        "completion_tokens_details": None,
                    }
                    if details
                    else None
                ),
                "usage_estimate_usd": cost,
                "latency_ms": 450,
                "success": True,
            }
            async with AsyncSession(storage) as s, s.begin():
                identity = (await s.get(db.Workspace, owner)).identity
                s.add(
                    db.ApiToken(
                        owner=owner,
                        id=tid,
                        digest=db.digest(tid),
                        issued_to=identity,
                        project="_personal",
                        label="shared",
                    )
                )
                await s.flush()
                s.add(
                    db.RequestLog(
                        owner=owner,
                        token_id=tid,
                        trace_id=tid,
                        scope="chat",
                        requested="test",
                        created=now - hours * 3600,
                        monitor={
                            "calls": [
                                {"role": "answer", "index": 0, "connection": "main"}
                            ]
                        },
                        data={
                            "benchmark": evaluation,
                            "outcome": "completed",
                            "total_tokens": 100,
                            "usage_estimate_usd": cost,
                            "attempts": [item],
                            "messages": ["sensitive-prompt"],
                            "private": "hidden",
                        },
                        delivery={"elapsed_ms": 520, "status": 200},
                    )
                )
            return tid

        trace = await journal(a, "alpha", 1, 3, 0.15)
        other = await journal(b, "beta", 2, 0.01)
        await journal(b, "test-run", 3, 1, 0.1, True)
        await journal(b, "old", 4, 24 * 31, 10)
        idp.login(c, "foreign", register=True)
        foreign = account(c)["workspaces"][0]["id"]
        denied = await journal(foreign, "private-model", 5, 2, 10)
        idp.login(c, "member")
        choices = "/api/account/logs/choices"
        result = c.get(choices)
        assert result.status_code == 200, result.text
        assert result.headers["cache-control"] == "no-store"
        assert set(result.json()["models"]) >= {"alpha", "beta"}
        assert not {"test-run", "old", "private-model"}.intersection(
            result.json()["models"]
        )
        assert "sensitive-prompt" not in result.text
        assert "test" in result.json()["targets"]
        assert "main" in result.json()["connections"]
        assert c.get(choices, params={"workspace_id": foreign}).status_code == 404
        assert "beta" not in c.get(choices, params={"workspace_id": a}).json()["models"]
        own = c.get("/api/workspace/logs/choices", headers={SCOPE: b})
        assert "alpha" not in own.json()["models"]
        assert "beta" in own.json()["models"]
        assert (
            "test-run" in c.get(choices, params={"mode": "evaluation"}).json()["models"]
        )
        for _ in range(2):
            combined = c.get("/api/account/activity", params={"period": "24h"})
            assert combined.status_code == 200, combined.text
            assert combined.headers["cache-control"] == "no-store"
            body = combined.json()
            assert "private-model" not in combined.text
            assert "sensitive-prompt" not in combined.text
            assert body["current"]["tokens"] == 200
            assert body["current"]["requests"] == 2
            assert body["current"]["cached_tokens"] == 60
            assert body["current"]["input_tokens"] == 160
            assert body["current"]["estimated_usd"] == 0.15
            assert body["current"]["priced"] == 1
            assert {m["name"] for m in body["models"]} == {"alpha", "beta"}
            assert {t["workspace_id"] for t in body["tokens"]} == {a, b}
            assert sum(p["requests"] for p in body["trend"]) == 2
            assert (
                c.get("/api/account/activity?mode=evaluation").json()["current"][
                    "requests"
                ]
                == 1
            )
            for owner, name in ((a, "alpha"), (b, "beta")):
                result = c.get("/api/workspace/activity", headers={SCOPE: owner}).json()
                assert [m["name"] for m in result["models"]] == [name]
                assert result["current"]["requests"] == 1
                if owner == b:
                    assert result["current"]["estimated_usd"] is None
                scoped = c.get(
                    "/api/account/activity", params={"workspace_id": owner}
                ).json()
                assert scoped["current"] == result["current"]
            assert (
                c.get(
                    "/api/account/activity", params={"workspace_id": foreign}
                ).status_code
                == 404
            )
            await rollups.refresh(storage, int(now))
        logs = "/api/account/logs"
        page = c.get(logs + "?limit=1").json()
        assert page["next_cursor"] == other
        assert page["items"][0]["workspace_id"] == b
        assert page["items"][0]["calls"][0]["model"] == "beta"
        assert page["items"][0]["input_tokens"] == 80
        assert page["items"][0]["output_tokens"] == 20
        assert c.get(logs + "?cursor=" + other).json()["items"][0]["trace_id"] == trace
        assert c.get(logs + "?cursor=" + denied).status_code == 400
        assert c.get(logs + "?workspace_id=" + foreign).status_code == 404
        assert len(c.get(logs + "?workspace_id=" + a).json()["items"]) == 1
        assert c.get(logs + "/" + denied).status_code == 404
        assert c.get(logs + "/" + trace + "?workspace_id=" + b).status_code == 404
        assert c.get(logs + "/" + trace + "?workspace_id=" + a).status_code == 200
        assert (
            c.get("/api/workspace/logs/" + other, headers={SCOPE: a}).status_code == 404
        )
        detail = c.get(logs + "/" + other)
        assert detail.status_code == 200
        assert detail.json()["job"]["workspace_id"] == b
        assert "sensitive-prompt" not in detail.text
        assert "hidden" not in detail.text
        for path in (
            logs,
            logs + "/" + trace,
            "/api/account/activity",
            "/api/account/tokens",
        ):
            assert c.get(path).headers["cache-control"] == "no-store"
        # A low volume model can be responsible for the most spend.
        for i in range(20, 32):
            await journal(b, "model-" + str(i), i, 1, cost=i / 100)
        await journal(b, "qwen3:4b-test", 33, 2)
        await rollups.refresh(storage, int(now))
        local_trace = await journal(b, "qwen3:4b-test", 34, 0.001, details=False)
        rows = c.get(logs, params={"model": "qwen3:4b-test"}).json()["items"]
        assert len(rows) == 2
        assert rows[0]["trace_id"] == local_trace
        assert rows[0]["calls"][0]["input_tokens"] is None
        assert c.get(logs + "/" + local_trace).json()["calls"][0]["tokens"] == 100
        for path in ["/api/account/activity", "/api/workspace/activity"]:
            response = c.get(path + "?measure=estimated_usd", headers={SCOPE: b})
            assert response.status_code == 200
            ranked = response.json()
            assert ranked["models"][0]["name"] == "model-31"
            assert ranked["tokens"][0]["id"] == f"{31:032x}"
            assert ranked["models"][-1]["id"] is None
            assert len(ranked["models"]) == 9
            assert not any(m["id"] == "qwen3:4b-test" for m in ranked["models"])
            totals = {m["name"]: m for m in ranked["model_totals"]}
            assert "Other models" not in totals
            assert "private-model" not in totals
            assert totals["qwen3:4b-test"] == {
                "name": "qwen3:4b-test",
                "requests": 2,
                "completed": 2,
                "calls": 2,
                "tokens": 200,
                "reported": 2,
                "priced": 0,
                # No channel recorded. A model label cannot establish local billing.
                "local": 0,
                "subscriptions": 0,
                "estimated_usd": None,
            }
            assert (
                sum(m["tokens"] for m in totals.values()) == ranked["current"]["tokens"]
            )
            assert (
                sum(m["tokens"] for m in ranked["models"])
                == ranked["current"]["tokens"]
            )
        c.cookies.clear()
        assert c.get(logs).status_code == 401


def test_workspace_model_catalog_interval(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "member", register=True)
        (first,) = account(c)["workspaces"]
        assert first["model_catalog_minutes"] == 60
        data = {"name": "Other", "model_catalog_minutes": 120}
        created = c.post(ROOT, headers=headers(c), json=data)
        assert created.status_code == 201, created.text
        other = created.json()
        assert other["model_catalog_minutes"] == 120
        path = ROOT + "/" + other["id"]
        data["version"] = other["version"]
        for invalid in (0, 1441, 1.5, True):
            assert (
                c.put(
                    path,
                    headers=headers(c),
                    json={**data, "model_catalog_minutes": invalid},
                ).status_code
                == 422
            )
        edited = c.put(
            path, headers=headers(c), json={**data, "model_catalog_minutes": 1440}
        )
        assert edited.status_code == 200, edited.text
        renamed = c.put(
            path,
            headers=headers(c),
            json={"name": "Renamed", "version": edited.json()["version"]},
        )
        assert renamed.json()["model_catalog_minutes"] == 1440
        assert {
            row["name"]: row["model_catalog_minutes"]
            for row in account(c)["workspaces"]
        } == {first["name"]: 60, "Renamed": 1440}
