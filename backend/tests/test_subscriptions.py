"""Device login must never replace another session's worker or bypass workspace limits."""

import asyncio
from contextlib import contextmanager
from unittest.mock import AsyncMock

import pytest
from api import subscriptions as device
from config.settings import AccountDefaults
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from gateway import Workers
from inference.pool import Account
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

HOME = "a" * 32
SUBSCRIPTION = {"auth": "chatgpt", "home_id": HOME}


@contextmanager
def rejected(code, message):
    with pytest.raises(HTTPException) as error:
        yield
    assert error.value.status_code == code
    assert message in error.value.detail


@pytest.fixture
async def user(storage):
    row = db.new_workspace("d" * 64)
    user = {"owner": row.id, "identity": row.identity, "csrf": "first"}
    async with AsyncSession(storage) as session, session.begin():
        session.add(row)
    return user


async def configure(storage, user, **values):
    async with AsyncSession(storage) as session, session.begin():
        row = await db.require_workspace(session, user["owner"])
        row.config = {**row.config, **values}


@pytest.fixture
async def manager(storage, tmp_path, monkeypatch):
    workers = Workers(tmp_path, storage)

    async def start_device(owner, name, home_id):
        home = tmp_path / home_id
        home.mkdir()
        return Account(name, "ws://unused", home=home)

    async def sign_in(account, challenge):
        challenge.set_result(("https://auth.openai.com/codex/device", "ABCD"))
        await asyncio.Event().wait()

    monkeypatch.setattr(workers, "start_device", start_device)
    monkeypatch.setattr(workers, "alive", lambda account: True)
    monkeypatch.setattr(workers, "stop", AsyncMock())
    monkeypatch.setattr(workers, "replace", AsyncMock())
    monkeypatch.setattr(device, "authorize", sign_in)
    subscriptions = device.Subscriptions(storage, workers)
    try:
        yield subscriptions
    finally:
        await subscriptions.close()


async def test_capacity_and_commit_both_require_registered_ownership(storage, user):
    for invalid in ({**user, "identity": "stranger"}, {**user, "owner": "local"}):
        with rejected(401, "Sign in"):
            await device.check_capacity(storage, invalid, "personal")
        with rejected(401, "Sign in"):
            await device.save(storage, invalid, "personal", HOME)
    with rejected(422, "Video"):
        await device.check_capacity(
            storage,
            user,
            "personal",
            AccountDefaults(revision=1, flags={}, video_generation=True),
        )
    await device.check_capacity(storage, user, "fixed")
    await configure(storage, user, accounts={"fixed": {}})
    for name, reason in (("fixed", "operator"), ("codex", "already in use")):
        with rejected(409, reason):
            await device.check_capacity(storage, user, name)
        with rejected(409, reason):
            await device.save(storage, user, name, HOME)
    with rejected(409, "operator"):
        await device.save(storage, user, "fixed", None)
    async with AsyncSession(storage) as session:
        row = await db.require_workspace(session, user["owner"])
        assert row.config["accounts"] == {"fixed": {}}
        assert row.revision == 1


async def test_account_limit_allows_reauthorization_but_rejects_late_additions(
    storage, user
):
    full = {f"worker-{n}": {} for n in range(63)}
    full["personal"] = SUBSCRIPTION
    await configure(storage, user, accounts=full)
    with rejected(409, "limit"):
        await device.check_capacity(storage, user, "other")
    await device.check_capacity(storage, user, "personal")
    with rejected(409, "limit"):
        await device.save(storage, user, "other", "b" * 32)
    async with AsyncSession(storage) as session:
        row = await db.require_workspace(session, user["owner"])
        assert row.config["accounts"] == full
        assert row.revision == 1


async def test_subscription_removal_checks_aliases_and_project_pins(storage, user):
    with rejected(404, "not found"):
        await device.save(storage, user, "personal", None)
    await configure(
        storage,
        user,
        accounts={"personal": SUBSCRIPTION},
        aliases={"chat": {"targets": [{"connection": "personal", "model": "gpt"}]}},
    )
    with rejected(409, "aliases"):
        await device.save(storage, user, "personal", None)
    await configure(
        storage,
        user,
        aliases={},
        projects={"app": {"providers": ["codex"], "pin": "personal"}},
    )
    with rejected(409, "project pins"):
        await device.save(storage, user, "personal", None)
    async with AsyncSession(storage) as session:
        row = await db.require_workspace(session, user["owner"])
        assert row.config["accounts"] == {"personal": SUBSCRIPTION}


async def test_session_ownership_replacement_and_expiry(manager, user):
    old = await manager.begin(user, "personal")
    owner = user["owner"]
    first = manager.pending[owner]
    other = {**user, "csrf": "other"}
    with rejected(409, "another session"):
        await manager.begin(other, "work")
    with rejected(404, "expired"):
        await manager.poll(other, old.attempt, True)
    for original, replacement in (("personal", "new"), ("work", "personal")):
        with rejected(409, "pending"):
            await manager.update_connection(user, original, replacement, 1, True)
    current = await manager.begin(user, "work")
    assert first.login.cancelled()
    assert first.expiry.cancelled()
    assert not first.account.home.exists()
    await manager.expire(owner, old.attempt)
    assert (await manager.poll(user, current.attempt)).status == "waiting"
    pending = manager.pending[owner]
    manager.schedule_expiry(owner, current.attempt)
    await asyncio.gather(*manager.expirations)
    assert not pending.account.home.exists()
    assert pending.login.cancelled()
    assert pending.expiry.cancelled()
    assert not manager.pending
    with rejected(409, "unavailable"):
        await manager.update_connection(user, "work", "new", 1, True)


async def test_pending_limit_and_shutdown(manager, user):
    manager.starting.update(str(i) for i in range(8))
    with rejected(429, "Too many"):
        await manager.begin(user, "personal")
    manager.starting.clear()
    await manager.begin(user, "personal")
    pending = manager.pending[user["owner"]]
    await manager.close()
    assert not manager.pending
    assert pending.login.cancelled()
    assert not pending.account.home.exists()


async def test_disconnect_cancels_a_pending_reauthorization(manager, user, storage):
    await device.save(storage, user, "personal", HOME)
    await manager.begin(user, "personal")
    pending = manager.pending[user["owner"]]
    await manager.disconnect(user, "personal")
    assert pending.login.cancelled()
    manager.workers.replace.assert_awaited_once_with(
        user["owner"], "personal", None, False
    )
    with rejected(404, "not found"):
        await manager.disconnect(user, "personal")


async def test_workspace_change_after_challenge_discards_new_credentials(
    manager, user, storage, monkeypatch
):
    async def successful(account, challenge):
        challenge.set_result(("https://auth.openai.com/codex/device", "ABCD"))
        (account.home / "auth.json").write_text("{}")

    monkeypatch.setattr(device, "authorize", successful)
    result = await manager.begin(
        user, "personal", AccountDefaults(revision=1, flags={})
    )
    pending = manager.pending[user["owner"]]
    await device.save(storage, user, "work", HOME)
    with rejected(409, "Workspace changed"):
        await manager.poll(user, result.attempt)
    assert pending.expiry.cancelled()
    assert not manager.pending
    assert not pending.account.home.exists()
    manager.workers.replace.assert_not_called()


@pytest.mark.parametrize("cancel", [True, False])
async def test_failed_start_removes_private_home_and_releases_capacity(
    manager, user, monkeypatch, cancel
):
    started = asyncio.Event()

    async def stalled(account, challenge):
        started.set()
        if cancel:
            await asyncio.Event().wait()
        raise ValueError("private details")

    monkeypatch.setattr(device, "authorize", stalled)
    task = asyncio.create_task(manager.begin(user, "personal"))
    await asyncio.wait_for(started.wait(), 5)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with rejected(502, "Could not start"):
            await task
    assert not manager.starting
    assert not manager.pending
    manager.workers.stop.assert_awaited_once()
    assert not manager.workers.stop.await_args.args[0].home.exists()


def test_subscription_api_without_device_workers():
    def current_user():
        return {"owner": "local"}

    api = FastAPI()
    device.routes(api, Depends(current_user), None)
    with TestClient(api) as client:
        response = client.post("/api/workspace/subscriptions/personal/login")
        assert response.status_code == 503
        assert response.json()["detail"] == "Device login unavailable"


@pytest.mark.parametrize(
    "invalid",
    [
        {"userCode": "\n"},
        {"userCode": "a" * 65},
        {"userCode": False},
        {"loginId": ""},
        {"type": "password"},
        {"verificationUrl": "https://example.invalid"},
    ],
)
def test_reject_unsafe_device_prompts(invalid):
    with pytest.raises(ValueError, match="Invalid device response"):
        device._device_challenge(
            {
                "type": "chatgptDeviceCode",
                "loginId": "active",
                "userCode": "ABCD",
                "verificationUrl": "https://auth.openai.com/codex/device",
                **invalid,
            }
        )
