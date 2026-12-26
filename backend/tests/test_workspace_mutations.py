"""Behavior of workspace operations at the browser and storage boundaries."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from api.workspace import INSIGHT_BATCH, TokenEdit, catalogs_response
from config.settings import OPENAI_BASE, AccountDefaults, Alias, Profile, Provider
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_workspace import ORIGIN, IdP, app

ROOT = "/api/workspace"
REMOTE = ROOT + "/providers/remote"
TARGET = {"connection": "remote", "model": "chat"}
DRAFT = {"method": "api_key", "provider_id": "openai", "api_key": "fixture"}
USER = {"owner": "local", "identity": "verified"}


@pytest.fixture
def workspace_client(storage):
    idp = IdP()
    with app(storage, idp) as client:
        idp.login(client, "owner", register=True)
        state = client.get(ROOT).json()
        client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": state["csrf_token"]})
        assert client.post(REMOTE, json=DRAFT).is_success
        yield client


def test_video_rules_and_breaker_are_owned_by_the_current_revision(workspace_client):
    client = workspace_client
    state = client.get(ROOT).json()
    rev = state["revision"]
    video = REMOTE + "/video"
    assert client.put(video, json={"revision": rev, "enabled": False}).json() == {
        "revision": rev + 1
    }
    assert client.put(video, json={"revision": rev, "enabled": True}).status_code == 409
    features = {
        "revision": rev + 1,
        "flags": {},
        "circuit_breaker": {"failure_threshold": 6},
    }
    assert client.put(ROOT + "/features/gone", json=features).status_code == 400
    assert client.put(ROOT + "/features/remote", json=features).is_success
    state = client.get(ROOT).json()
    assert state["providers"]["remote"]["video_generation"] is False
    assert state["features"]["remote"]["circuit_breaker"]["failure_threshold"] == 6
    assert state["revision"] == rev + 2


def test_unavailable_subscription_controls_cannot_change_the_workspace(
    workspace_client,
):
    client = workspace_client
    rev = client.get(ROOT).json()["revision"]
    budget = REMOTE + "/quota-budget"
    result = client.put(budget, json={"revision": rev, "quota_caps": {"300": 5}})
    assert result.status_code == 422
    assert result.json() == {"detail": "Subscription usage unavailable"}
    assert (
        client.put(budget, json={"revision": rev, "quota_caps": {}}).status_code == 400
    )
    rename = {"revision": rev, "name": "new", "subscription": True}
    connection = ROOT + "/connections/remote"
    assert (
        client.patch(connection, json={**rename, "settings": DRAFT}).status_code == 422
    )
    assert client.patch(connection, json=rename).status_code == 503
    assert (
        client.put(ROOT + "/tokens/absent/status", json={"paused": True}).status_code
        == 404
    )
    assert client.get(ROOT).json()["revision"] == rev


def test_alias_input_errors_distinguish_invalid_schema_missing_search_and_conflicts(
    workspace_client, monkeypatch
):
    client = workspace_client
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    rev = client.get(ROOT).json()["revision"]
    path = ROOT + "/aliases/route"

    def create(**options):
        return client.post(
            path, json={"revision": rev, "alias": {"targets": [TARGET], **options}}
        )

    invalid = create(output_schema={"type": "private-value"})
    assert invalid.status_code == 422
    message = invalid.json()["detail"]
    assert message.startswith("Output schema at ")
    assert "private-value" not in message
    assert create(search_provider="searxng").json() == {
        "detail": "SearXNG is not configured."
    }
    assert create().json() == {"revision": rev + 1}
    rev += 1
    conflict = create()
    assert conflict.status_code == 409
    assert "already exists" in conflict.json()["detail"]
    assert client.get(ROOT).json()["revision"] == rev


@pytest.mark.parametrize(
    "failure,status,message",
    [
        (db.WorkspaceMissing("private-value"), 404, "Workspace not found"),
        (
            OperationalError("private-value", {}, ConnectionError()),
            503,
            "Workspace temporarily unavailable",
        ),
        (OSError("private-value"), 400, "Invalid operation"),
    ],
)
def test_mutation_errors_are_private_and_uncacheable(
    workspace_client, monkeypatch, failure, status, message
):
    client = workspace_client
    rev = client.get(ROOT).json()["revision"]

    async def unavailable(*args, **kwargs):
        raise failure

    with monkeypatch.context() as context:
        context.setattr(db, "mutate", unavailable)
        response = client.delete(REMOTE)
    assert response.status_code == status
    assert response.json() == {"detail": message}
    assert "no-store" in response.headers["cache-control"]
    assert client.get(ROOT).json()["revision"] == rev


async def test_batched_catalog_output_preserves_escaped_ids_and_validates_last_entry():
    details = {
        f'model"{i}\\\n': {
            "values": {"context": float(i)},
            "sources": {},
            "times": {},
            "stale": [],
            "overrides": {},
            "windows": {},
            "endpoints": {},
            "subscription": False,
        }
        for i in range(INSIGHT_BATCH * 2 + 1)
    }
    items = [{"source": "small"}, {"source": "large", "insights": details}]
    response = await catalogs_response(items)
    small, large = json.loads(response.body)
    assert small["insights"] is None
    assert large["source"] == "large"
    assert {m: v["values"] for m, v in large["insights"].items()} == {
        m: v["values"] for m, v in details.items()
    }
    assert response.headers["cache-control"] == "no-store"
    details["corrupt"] = {}
    with pytest.raises(ValidationError):
        await catalogs_response(items)


@pytest.fixture
async def verified(storage):
    async with AsyncSession(storage) as session, session.begin():
        row = await db.require_workspace(session, "local")
        row.identity = USER["identity"]
        row.registered_at = 1
    return storage


async def test_invalid_mutations_leave_no_partial_credentials_or_revision(verified):
    provider = Provider(base_url=OPENAI_BASE, provider_id="openai")
    for name, action, values, message in (
        (
            "remote",
            "add",
            {"provider": provider, "method": "api_key"},
            "API key required",
        ),
        (
            "remote",
            "add",
            {"provider": provider, "key": "not valid"},
            "Invalid provider credential",
        ),
        ("one", "add", {"provider": provider}, "Connection name already in use"),
        ("one", "unknown", {}, "Unknown action"),
    ):
        with pytest.raises(ValueError, match=message):
            await db.mutate(verified, "local", action, name=name, **values)
    async with AsyncSession(verified) as session:
        row = await db.require_workspace(session, "local")
        assert row.revision == 1
        assert not row.credentials
        assert not row.config["providers"]


async def test_account_and_provider_credentials_must_match_their_origin(verified):
    with pytest.raises(ValueError, match="no saved API key"):
        db.account_key("local", "one", Profile())
    with pytest.raises(TypeError, match="mapped attribute"):
        db.attribute("id")
    async with AsyncSession(verified) as session:
        row = await db.require_workspace(session, "local")
        row.config["providers"]["remote"] = {"base_url": OPENAI_BASE}
        row.credentials["remote"] = db.seal(
            "elsewhere", "remote", OPENAI_BASE, "sample"
        )
        with pytest.raises(ValueError, match="credential binding"):
            db.read_key(row, "remote")
        row.credentials["remote"] = (
            db.cipher()
            .encrypt(json.dumps(["local", "remote", OPENAI_BASE, 42]).encode())
            .decode()
        )
        with pytest.raises(ValueError, match="Invalid provider key"):
            db.read_key(row, "remote")


async def test_blank_token_names_and_stale_sessions_do_not_change_grants(verified):
    with pytest.raises(ValueError, match="Invalid token name"):
        await db.issue(verified, USER, " ", "app")
    token = await db.issue(verified, USER, "Test", "app")
    identifier = token["id"]
    with pytest.raises(ValueError, match="Invalid token name"):
        await db.mutate(verified, "local", "rename", name=identifier, label=" ")
    with pytest.raises(ValueError):
        await db.manage_token(
            verified, {**USER, "identity": "other"}, identifier, paused=True
        )
    with pytest.raises(ValueError):
        await db.manage_token(
            verified,
            USER,
            identifier,
            TokenEdit.model_validate({"name": "new", "project": "gone", "policy": {}}),
        )
    state = await db.mutate(verified, "local", "show")
    assert [t["name"] for t in state["tokens"]] == ["Test"]


async def test_connection_edits_recheck_the_owner_kind_and_refresh_lease(verified):
    for user, subscription, message in (
        ({**USER, "identity": "other"}, False, "Sign in again"),
        (USER, True, "Subscription settings"),
        (USER, False, "no longer exists"),
    ):
        with pytest.raises(db.ConnectionConflict, match=message):
            await db.update_connection(
                verified, user, "one", "another", 1, subscription
            )
    async with AsyncSession(verified) as session, session.begin():
        row = await db.require_workspace(session, "local")
        row.config = {
            **row.config,
            "providers": {
                "remote": {
                    "oauth": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                }
            },
        }
        session.add(
            db.OAuthRefresh(
                owner="local",
                name="remote",
                expires=datetime.now(UTC) + timedelta(minutes=1),
                ticket="active",
            )
        )
    with pytest.raises(db.ConnectionConflict, match="refreshing"):
        await db.update_connection(verified, USER, "remote", "new", 1, False)
    async with AsyncSession(verified) as session:
        row = await db.require_workspace(session, "local")
        assert set(row.config["providers"]) == {"remote"}
        assert row.revision == 1


async def test_rename_updates_evaluators_and_credential_rotation_invalidates_cached_usage(
    verified,
):
    provider = Provider(base_url=OPENAI_BASE, provider_id="openai")
    await db.mutate(
        verified, "local", "add", name="remote", provider=provider, key="old"
    )
    alias = Alias.model_validate(
        {"targets": [TARGET], "evaluator": {**TARGET, "criteria": "Answer clearly"}}
    )
    await db.mutate(
        verified, "local", "create_alias", name="smart", revision=2, alias=alias
    )
    async with AsyncSession(verified) as session, session.begin():
        session.add(
            db.InventorySnapshot(
                owner="local", name="remote", checked=10, data={"models": ["old"]}
            )
        )
        session.add(
            db.ConnectionUsage(
                owner="local", name="remote", activity={"quota": {}, "requests": 3}
            )
        )
        row = await db.require_workspace(session, "local")
        raw = json.loads(json.dumps(row.config))
        db.set_preferences(
            raw,
            "remote",
            AccountDefaults.model_validate(
                {"flags": {}, "revision": 3, "circuit_breaker": {"scope": "connection"}}
            ),
        )
        row.config = raw
    await db.update_connection(
        verified, USER, "remote", "remote", 3, False, provider=provider, key="new"
    )
    await db.update_connection(verified, USER, "remote", "renamed", 4, False)
    async with AsyncSession(verified) as session:
        row = await db.require_workspace(session, "local")
        assert db.read_key(row, "renamed") == "new"
        assert row.config["aliases"]["smart"]["evaluator"]["connection"] == "renamed"
        assert (
            row.config["features"]["renamed"]["circuit_breaker"]["scope"]
            == "connection"
        )
        assert not (await session.exec(select(db.InventorySnapshot))).all()
        usage = await session.get(db.ConnectionUsage, ("local", "renamed"))
        assert usage.activity == {"requests": 3}


async def test_alias_history_rotates_without_deleting_recent_versions(verified):
    for revision in range(1, 24):
        alias = Alias.model_validate(
            {
                "targets": [{"connection": "one", "model": "chat"}],
                "description": str(revision),
            }
        )
        await db.mutate(
            verified,
            "local",
            "create_alias" if revision == 1 else "update_alias",
            name="smart",
            revision=revision,
            alias=alias,
        )
    async with AsyncSession(verified) as session:
        versions = (
            await session.exec(
                select(db.AliasVersion).order_by(db.AliasVersion.revision)
            )
        ).all()
        assert len(versions) <= 20
        assert [v.data["description"] for v in versions[-3:]] == ["21", "22", "23"]
