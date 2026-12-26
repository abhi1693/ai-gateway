"""Run operator commands against a private PostgreSQL schema."""

import asyncio
import io
import json
import os
import runpy
import sys
from pathlib import Path

import manage
import pytest
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

ENDPOINT = "https://api.openai.com/v1"


@pytest.fixture
async def command(storage, monkeypatch, capsys):
    async with AsyncSession(storage) as session, session.begin():
        row = await db.require_workspace(session, "local")
        row.identity = "owner"
        row.registered_at = 1

    monkeypatch.setattr(db, "engine", lambda: storage)

    async def execute(*args, body="", owner="local", error=None):
        monkeypatch.setattr(sys, "argv", ["router-admin", "--workspace", owner, *args])
        monkeypatch.setattr(sys, "stdin", io.StringIO(body))
        previous = os.umask(0o077)
        try:
            if error is not None:
                with pytest.raises(SystemExit) as failure:
                    await manage.main()
                assert failure.value.code == 2
            elif args[0] == "show":
                await asyncio.to_thread(
                    runpy.run_path, str(Path(manage.__file__)), run_name="__main__"
                )
            else:
                await manage.main()
        finally:
            os.umask(previous)
        out, err = capsys.readouterr()
        if error is not None:
            assert not out
            assert error in err
            assert "private-value" not in err
        else:
            assert not err
        return json.loads(out) if out else None

    return execute


async def test_operator_rejects_unknown_workspace_and_alias_input(command):
    await command("show", owner="absent", error="Unknown workspace")
    await command("export-alias", "missing", error="Invalid alias")
    await command(
        "apply-alias",
        "new",
        "--revision",
        "1",
        body="x" * 262145,
        error="Invalid alias",
    )
    assert (await command("show"))["revision"] == 1


async def test_operator_accounts_pins_and_cleanup(storage, command):
    await command("set-account", "team")
    await command("set-account", "other", "--key-stdin", body="private-value\n")
    await command(
        "set-project", "native", "--provider", "codex", "--pin", "team", "--native"
    )
    await command("auto-reset", "on")
    state = await command("show")
    assert set(state["managed_accounts"]) == {"one", "team", "other"}
    assert state["pins"] == {"native": "team"}
    assert state["native_projects"] == ["native"]
    assert "private-value" not in json.dumps(state)
    async with AsyncSession(storage) as session:
        row = await db.require_workspace(session, "local")
        assert row.config["auto_reset"] is True
        assert row.config["accounts"]["other"]["auth"] == "api"
    await command("remove-account", "team", error="pinned account")
    await command("remove-account", "missing", error="Unknown account")
    await command(
        "set-project", "_personal", "--provider", "codex", error="Reserved project"
    )
    await command(
        "set-account",
        "other",
        "--key-stdin",
        body="bad private-value",
        error="Invalid account key",
    )
    assert (await command("show"))["revision"] == state["revision"]
    await command("set-project", "native", "--provider", "codex", "--pin", "one")
    await command("disable", "team", "demo")
    await command("remove-account", "team")
    state = await command("show")
    assert "team" not in state["rules"]
    assert "team" not in state["managed_accounts"]


async def test_operator_keeps_browser_subscription_homes_and_managed_quota(
    storage, command
):
    async with AsyncSession(storage) as session, session.begin():
        row = await db.require_workspace(session, "local")
        accounts = {
            "one": {
                "auth": "chatgpt",
                "quota_caps": {"300": 90},
                "quota_tracking": {"300": 80},
            },
            "web": {"auth": "chatgpt", "home_id": "b" * 32},
        }
        row.config = {**row.config, "accounts": accounts}
    for action in ("set-account", "remove-account"):
        await command(action, "web", error="Providers page")
    await command("set-account", "one")
    state = await command("show")
    assert state["quota_caps"]["one"] == {"300": 90}
    assert state["quota_tracking"]["one"] == {"300": 80}
    assert state["subscriptions"] == ["web"]


async def test_operator_updates_provider_without_revealing_stdin_key(storage, command):
    await command(
        "add",
        "remote",
        ENDPOINT,
        "--project",
        "app",
        "--key-stdin",
        body="private-value\n",
    )
    await command("update", "remote", ENDPOINT, "--concurrency", "3")
    state = await command("show")
    assert state["providers"]["remote"]["concurrency"] == 3
    assert "private-value" not in json.dumps(state)
    assert state["projects"]["app"] == ["codex", "remote"]
    async with AsyncSession(storage) as session:
        assert (
            db.read_key(await db.require_workspace(session, "local"), "remote")
            == "private-value"
        )
    await command("enable", "remote", "chat")
    assert (await command("show"))["rules"]["remote"] == {"chat": True}
    await command("add", "remote", ENDPOINT, error="Provider conflict")
    await command("remove", "remote")
    assert "remote" not in (await command("show"))["providers"]


async def test_invalid_provider_settings_return_usage_error_without_a_traceback(
    command,
):
    await command(
        "add",
        "private",
        "https://user:private-value@provider.test/v1",
        error="Invalid provider settings",
    )
    assert (await command("show"))["revision"] == 1
