"""Workspace cache administration and inspection across failures and concurrent changes."""

from unittest.mock import AsyncMock

import httpx
import pytest
from caching import delivery, inspection
from caching.config import tag
from caching.store import Driver, MemoryStore, Record
from fastapi import FastAPI, Request
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_account import SCOPE
from test_cache_admin import ACCOUNT, CONNECTIONS, DRAFT, WORKSPACE
from test_cache_entries import ENTRIES, answer_url
from test_playground import SEND, signed_in, submission
from test_response_cache import enable_workspace


def cache_for(client):
    return client.app.routes[-1].app.cache


def test_reject_local_edits_driver_replacement_and_non_default_reassignment(storage):
    with signed_in(storage) as (client, _):
        initial = client.get(WORKSPACE).json()
        body = {**DRAFT, "revision": initial["revision"]}
        local = client.put(CONNECTIONS + "/local", json=body)
        assert local.status_code == 409
        assert "Local" in local.json()["detail"]
        created = client.post(CONNECTIONS, json=body)
        assert created.status_code == 201
        path = CONNECTIONS + "/" + created.json()["id"]
        cache_for(client).drivers.register(Driver("other", MemoryStore))
        revision = body["revision"] + 1
        update = client.put(
            path, json={**body, "driver": "other", "revision": revision}
        )
        assert update.status_code == 409
        assert "driver" in update.json()["detail"]
        removed = client.delete(
            path, params={"revision": revision, "replacement_id": "local"}
        )
        assert removed.status_code == 409
        assert "current default" in removed.json()["detail"]
        current = client.get(WORKSPACE).json()
        assert current["revision"] == revision
        assert current["connection_id"] == "local"
        assert current["connections"][1]["driver"] == "memory"


async def test_connection_limit_and_unknown_cache_inspection(storage):
    with signed_in(storage) as (client, _):
        owner = client.headers[SCOPE]
        connections = {
            f"{index:032x}": {**DRAFT, "name": f"Storage {index}"}
            for index in range(32)
        }
        async with AsyncSession(storage) as session, session.begin():
            row = await db.require_workspace(session, owner, lock=True)
            row.cache_config = {"connections": connections}
        state = client.get(WORKSPACE).json()
        added = client.post(CONNECTIONS, json={**DRAFT, "revision": state["revision"]})
        assert added.status_code == 409
        assert "32 custom caches" in added.json()["detail"]
        assert client.get(CONNECTIONS + "/" + "f" * 32 + "/entries").status_code == 404
        assert client.get(WORKSPACE).json() == state


def test_failed_probe_and_unavailable_default_leave_configuration_intact(
    storage, monkeypatch
):
    with signed_in(storage) as (client, _):
        cache = cache_for(client)
        initial = client.get(WORKSPACE).json()
        monkeypatch.setattr(cache, "probe", AsyncMock(side_effect=OSError("private")))
        probe = client.post(WORKSPACE + "/test", json=DRAFT)
        assert probe.json()["ok"] is False
        assert "private" not in probe.text
        with monkeypatch.context() as patch:
            patch.setattr(
                cache.stores["memory"], "health", AsyncMock(return_value=False)
            )
            rejected = client.post(
                CONNECTIONS,
                json={**DRAFT, "revision": initial["revision"], "make_default": True},
            )
            assert rejected.status_code == 422
        assert client.get(WORKSPACE).json() == initial


def test_missing_locked_profile_reports_conflict_without_saving_defaults(
    storage, monkeypatch
):
    with signed_in(storage) as (client, _):
        initial = client.get(ACCOUNT).json()
        get = AsyncSession.get

        async def missing(session, model, *args, **kwargs):
            if model is db.AccountProfile and kwargs.get("with_for_update"):
                return None
            return await get(session, model, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "get", missing)
        saved = client.put(
            ACCOUNT,
            json={"revision": initial["revision"], "defaults": {"response": "on"}},
        )
        assert saved.status_code == 409
        assert client.get(ACCOUNT).json() == initial


async def test_clear_alias_and_workspace_require_live_references_and_current_revision(
    storage,
):
    with signed_in(storage) as (client, token):
        alias = {
            "alias": {
                "enabled": False,
                "published": False,
                "targets": [{"connection": "first", "model": "m"}],
            },
            "revision": token["revision"],
        }
        made = client.post("/api/workspace/aliases/brief", json=alias)
        assert made.is_success, made.text
        cache = cache_for(client)
        owner = client.headers[SCOPE]
        memory = cache.stores["memory"]
        limits = cache.limits(owner, "local", cache.local())
        for key in ("brief", "other"):
            tags = {tag(owner), tag(owner, "alias", key)}
            assert await memory.publish(key, Record(b"value", 1), 30, tags, limits)
        revision = client.get(WORKSPACE).json()["revision"]
        stale = client.post(WORKSPACE + "/clear", json={"revision": revision + 1})
        assert stale.status_code == 409
        assert client.post(WORKSPACE + "/aliases/missing/clear").status_code == 404
        cleared = client.post(WORKSPACE + "/aliases/brief/clear")
        assert cleared.json() == {"removed": 1}
        assert await memory.read("brief") is None
        assert await memory.read("other")
        purged = client.post(WORKSPACE + "/clear", json={"revision": revision})
        assert purged.json() == {"removed": 1}
        assert await memory.read("other") is None


def test_inspection_handles_missing_driver_and_driver_errors_without_leaking_details(
    storage, monkeypatch
):
    with signed_in(storage) as (client, _):
        stores = cache_for(client).stores
        monkeypatch.setattr(
            stores["memory"], "list_entries", AsyncMock(side_effect=OSError("private"))
        )
        error = client.get(ENTRIES)
        assert error.status_code == 503
        assert error.json() == {"detail": inspection.UNAVAILABLE}
        with monkeypatch.context() as patch:
            patch.delitem(stores, "memory")
            assert client.get(ENTRIES).status_code == 503


def test_inspection_rejects_answer_from_another_trace():
    answer = {
        "version": 1,
        "route": {"connection": "a", "target": "a/m", "model": "m"},
        "source_trace": "first",
    }
    saved = delivery.pack(answer, "index", 1, "signer")
    with pytest.raises(ValueError, match="invalid_cache_reference"):
        inspection.answer_text("index", saved, "signer", "other")


@pytest.mark.parametrize("change", ["before", "during", "member"])
async def test_inspection_rechecks_identity_after_decoding(storage, change):
    with signed_in(storage) as (client, token):
        enable_workspace(client)
        response = client.post(SEND, json=submission(token))
        path = answer_url(response)
        assert client.get(path).status_code == 200
        async with AsyncSession(storage) as session:
            identity = await session.scalar(
                select(db.ApiToken.issued_to).where(db.ApiToken.id == token["token_id"])
            )
        owner = client.headers[SCOPE]
        original = {"identity": identity, "member": identity, "owner": owner}
        changed = {**original, "member" if change == "member" else "identity": "other"}
        sessions = iter([changed] if change == "before" else [original, changed])

        async def require(request: Request):
            return next(sessions)

        api = FastAPI()
        inspection.install(
            api, require, storage, cache_for(client), CONNECTIONS + "/{cid}/entries"
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="https://test"
        ) as reader:
            missing = await reader.get(path)
        assert missing.status_code == 404
        assert missing.json() == {"detail": inspection.MISSING}
        assert "reply" not in missing.text
        assert client.get(path).status_code == 200
