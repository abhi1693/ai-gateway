"""Browser session scope, independent cache revisions and connection lifecycle."""

from test_account import SCOPE, account, create, headers
from test_workspace import PROVIDER, IdP, app

ACCOUNT = "/api/account/caching"
WORKSPACE = "/api/workspace/caching"
CONNECTIONS = WORKSPACE + "/connections"
DRAFT = {
    "driver": "memory",
    "name": "Article summaries",
    "memory_mib": 16,
    "entry_kib": 128,
}


def test_cache_admin_lifecycle(storage):
    idp = IdP()
    with app(storage, idp) as client:
        assert client.get(WORKSPACE).status_code == 401
        idp.login(client, "member", register=True)
        h = headers(client)
        workspace = client.get("/api/workspace").json()
        first = client.get(WORKSPACE)
        assert first.status_code == 200, first.text
        assert first.headers["cache-control"] == "no-store"
        initial = first.json()
        assert initial["gateway"]["response_cache_policy"] == "opt_in"
        assert initial["connection_id"] == "local"
        assert [d["key"] for d in initial["drivers"]] == ["memory"]
        memory = initial["drivers"][0]
        assert memory["defaults"] == {"memory_mib": 64, "entry_kib": 512}
        assert memory["maximum"] == {"memory_mib": 256, "entry_kib": 512}
        assert set(memory["capabilities"]) == {"exact", "deduplicate"}
        assert initial["connections"][0]["name"] == "Local"
        assert client.post(CONNECTIONS, json=DRAFT).status_code == 403
        probe = client.post(WORKSPACE + "/test", headers=h, json=DRAFT)
        assert probe.status_code == 200
        assert probe.json()["ok"]
        assert client.get(WORKSPACE).json() == initial
        for changes in (
            {"driver": "redis"},
            {"url": "http://host"},
            {"entry_kib": 0},
            {"entry_kib": 513},
            {"memory_mib": 257},
            {"memory_mib": True},
        ):
            assert (
                client.post(
                    WORKSPACE + "/test", headers=h, json={**DRAFT, **changes}
                ).status_code
                == 422
            )
        body = {**DRAFT, "revision": 1, "make_default": True}
        added = client.post(CONNECTIONS, headers=h, json=body)
        assert added.status_code == 201, added.text
        cid = added.json()["id"]
        state = client.get(WORKSPACE).json()
        assert state["connection_id"] == cid
        assert state["revision"] == 2
        assert client.get("/api/workspace").json()["revision"] == workspace["revision"]
        assert client.post(CONNECTIONS, headers=h, json=body).status_code == 409
        for name in ("  article SUMMARIES ", "Local"):
            duplicate = {**body, "name": name, "revision": 2}
            assert (
                client.post(CONNECTIONS, headers=h, json=duplicate).status_code == 409
            )
        link = CONNECTIONS + "/" + cid
        assert client.delete(link + "?revision=2", headers=h).status_code == 409
        assert (
            client.delete(
                link + "?revision=2&replacement_id=" + cid, headers=h
            ).status_code
            == 409
        )
        renamed = {**DRAFT, "name": "Articles", "revision": 2, "memory_mib": 4}
        assert client.put(link, headers=h, json=renamed).status_code == 200
        assert client.put(link, headers=h, json=renamed).status_code == 409
        assert (
            client.post(link + "/clear", headers=h, json={"revision": 3}).status_code
            == 200
        )
        changed = client.get(WORKSPACE).json()
        assert changed["connections"][1]["id"] == cid
        assert changed["connections"][1]["name"] == "Articles"
        assert changed["connection_id"] == cid
    with app(storage, idp) as client:
        idp.login(client, "member")
        assert client.get(WORKSPACE).json() == changed
        h = headers(client)
        defaults = {
            "revision": changed["revision"],
            "account_revision": 1,
            "defaults": {"response": "on"},
            "connection_id": "local",
        }
        assert client.put(WORKSPACE, headers=h, json=defaults).status_code == 200
        rev = client.get(WORKSPACE).json()["revision"]
        assert client.delete(link + f"?revision={rev}", headers=h).status_code == 204
        new = client.post(CONNECTIONS, headers=h, json={**body, "revision": rev + 1})
        assert new.json()["id"] != cid


def test_cache_admin_scope_references_and_restores(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "owner", register=True)
        workspace = account(c)["workspaces"][0]["id"]
        h = headers(c)
        created = c.post(CONNECTIONS, headers=h, json={**DRAFT, "revision": 1})
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        link = CONNECTIONS + "/" + cid
        other = create(c)["id"]
        c.headers[SCOPE] = other
        assert c.delete(link + "?revision=1", headers=h).status_code == 404
        account_change = {
            "defaults": {"response": "off", "prompt": "on", "ttl_seconds": 90},
            "revision": 1,
        }
        assert c.put(ACCOUNT, headers=h, json=account_change).status_code == 200
        assert c.put(ACCOUNT, headers=h, json=account_change).status_code == 409
        assert c.get(ACCOUNT).json()["revision"] == 2
        for wid in (other, workspace, create(c, "New")["id"]):
            c.headers[SCOPE] = wid
            assert c.get(WORKSPACE).json()["account"]["response"] == "off"
        c.headers[SCOPE] = other
        change = {
            "defaults": {},
            "connection_id": cid,
            "account_revision": 1,
            "revision": 1,
        }
        assert c.put(WORKSPACE, headers=h, json=change).status_code == 409
        assert (
            c.put(
                WORKSPACE, headers=h, json={**change, "account_revision": 2}
            ).status_code
            == 422
        )
        url = "/api/workspace/aliases/brief"

        def alias(conn):
            return {
                "alias": {
                    "published": False,
                    "enabled": False,
                    "targets": [{"connection": "first", "model": "m"}],
                    "cache": {"response": {"policy": "off", "connection_id": conn}},
                },
                "revision": c.get("/api/workspace").json()["revision"],
            }

        for wid in (other, workspace):
            c.headers[SCOPE] = wid
            assert c.post(
                "/api/workspace/providers/first",
                headers=h,
                json={**PROVIDER, "api_key": "secret"},
            ).is_success
            result = c.post(url, headers=h, json=alias(cid))
            assert result.status_code == (200 if wid == workspace else 409), result.text
        assert c.delete(link + "?revision=2", headers=h).status_code == 409
        assert c.put(url, headers=h, json=alias("local")).status_code == 200
        assert c.delete(link + "?revision=2", headers=h).status_code == 204
        assert c.put(url, headers=h, json=alias(cid)).status_code == 409
        idp.login(c, "independent", register=True)
        assert c.get(WORKSPACE).json()["account"]["response"] == "inherit"
        assert c.get(WORKSPACE, headers={SCOPE: workspace}).status_code == 404


async def test_cache_admin_unavailable_and_probe_isolation(storage):
    from caching.config import Cache, Connection
    from caching.store import Record
    from sqlmodel.ext.asyncio.session import AsyncSession
    from storage import database as db

    cache = Cache()
    conn = Connection.model_validate(DRAFT)
    limits = cache.limits("owner", "local", cache.local())
    async with cache.lifespan():
        store = cache.stores["memory"]
        assert await store.publish("live", Record(b"answer", 1), 30, {"tag"}, limits)
        assert await cache.probe(conn)
        assert not cache.activity
        assert store.usage(limits.bucket).entries == 1
        assert (await store.read("live")).record.payload == b"answer"
    assert not await store.read("live")
    assert not await store.health()
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "missing", register=True)
        async with AsyncSession(storage) as s, s.begin():
            row = await db.require_workspace(s, c.headers[SCOPE], lock=True)
            row.cache_config = {
                "connections": {"f" * 32: {**DRAFT, "driver": "uninstalled"}}
            }
        state = c.get(WORKSPACE).json()
        assert not state["connections"][1]["available"]
        assert (
            c.put(
                WORKSPACE,
                headers=headers(c),
                json={
                    "revision": state["revision"],
                    "account_revision": state["account_revision"],
                    "defaults": {},
                    "connection_id": "f" * 32,
                },
            ).status_code
            == 422
        )
        assert (
            c.post(
                WORKSPACE + "/test",
                headers=headers(c),
                json={**DRAFT, "driver": "uninstalled"},
            ).status_code
            == 422
        )


async def test_cache_admin_import_preview_rejects_deleted_binding(storage, monkeypatch):
    import io
    import json
    from types import SimpleNamespace

    import manage
    import pytest
    from sqlmodel.ext.asyncio.session import AsyncSession
    from storage import database as db
    from test_aliases import A, setup

    await setup(storage, {})
    async with AsyncSession(storage) as session:
        ws = await session.get(db.Workspace, "local")
    alias = {"targets": [A], "cache": {"response": {"connection_id": "a" * 32}}}
    args = SimpleNamespace(
        name="test", action="import-alias", revision=ws.revision, apply=False
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(alias)))
    with pytest.raises(db.ConnectionConflict):
        await manage.alias_command(storage, ws, args)


def test_cache_admin_replace_default_and_delete_local(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "switcher", register=True)
        h = headers(c)

        def add(name, revision):
            return (
                c.post(
                    CONNECTIONS,
                    headers=h,
                    json={
                        **DRAFT,
                        "revision": revision,
                        "name": name,
                        "make_default": True,
                    },
                )
                .raise_for_status()
                .json()["id"]
            )

        cid = add("Cache", 1)
        link = CONNECTIONS + "/" + cid
        for replacement in (cid, "a" * 32):
            assert (
                c.delete(
                    link + "?revision=2&replacement_id=" + replacement, headers=h
                ).status_code
                == 409
            )
        assert (
            c.delete(link + "?revision=1&replacement_id=local", headers=h).status_code
            == 409
        )
        assert c.get(WORKSPACE).json()["connection_id"] == cid
        result = c.delete(link + "?revision=2&replacement_id=local", headers=h)
        assert result.status_code == 204, result.text
        config = c.get(WORKSPACE).json()
        assert config["connection_id"] == "local"
        assert config["revision"] == 3
        assert [row["id"] for row in config["connections"]] == ["local"]
        replacement = add("Cache", 3)
        assert replacement != cid
        assert c.delete(CONNECTIONS + "/local?revision=4", headers=h).status_code == 204
        assert c.delete(CONNECTIONS + "/local?revision=5", headers=h).status_code == 404
        assert (
            c.delete(
                CONNECTIONS + "/" + replacement + "?revision=5&replacement_id=local",
                headers=h,
            ).status_code
            == 409
        )
        assert c.post(
            "/api/workspace/providers/first",
            headers=h,
            json={**PROVIDER, "api_key": "secret"},
        ).is_success
        alias = {
            "targets": [{"connection": "first", "model": "m"}],
            "cache": {"response": {"connection_id": "local"}},
        }
        assert (
            c.post(
                "/api/workspace/aliases/pinned",
                headers=h,
                json={
                    "alias": alias,
                    "revision": c.get("/api/workspace").json()["revision"],
                },
            ).status_code
            == 409
        )

    with app(storage, idp) as c:
        idp.login(c, "switcher")
        config = c.get(WORKSPACE).json()
        assert config["connection_id"] == replacement
        assert [row["id"] for row in config["connections"]] == [replacement]
        recreated = c.post(
            CONNECTIONS,
            headers=headers(c),
            json={**DRAFT, "name": "Local", "revision": 5},
        )
        assert recreated.status_code == 201
        assert recreated.json()["id"] != "local"
