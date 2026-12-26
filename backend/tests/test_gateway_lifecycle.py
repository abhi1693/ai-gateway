"""Supervisor lifecycle with temporary homes and simulated child processes."""

import asyncio
import json
import signal
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import gateway
import httpx
import pytest
from api import subscriptions, workspace
from catalog_sync import private_refresh
from fastapi.testclient import TestClient
from inference import service
from pydantic import SecretStr
from starlette.testclient import WebSocketDenialResponse

OWNER = "a" * 32


@pytest.fixture
def workers(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "WORKERS", tmp_path / "workers.json")
    result = gateway.Workers(tmp_path, Mock())
    result.sqlite = tmp_path / "sqlite"
    return result


async def test_readiness_shares_inflight_check_and_rechecks_shutdown(monkeypatch):
    running = asyncio.Event()
    finish = asyncio.Event()
    stopping = asyncio.Event()

    async def check(engine):
        running.set()
        await finish.wait()

    current = AsyncMock(side_effect=check)
    monkeypatch.setattr(gateway.database, "require_current", current)
    observer = Mock()
    app = gateway.health([], Mock(), stopping, observer)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://health.test"
    ) as client:
        first = asyncio.create_task(client.get("/readyz"))
        await asyncio.wait_for(running.wait(), 2)
        second = asyncio.create_task(client.get("/readyz"))
        await asyncio.sleep(0)
        stopping.set()
        finish.set()
        for reply in await asyncio.gather(first, second):
            assert reply.status_code == 503
            assert reply.headers["cache-control"] == "no-store"
            assert reply.text == "unavailable\n"
        assert (await client.get("/readyz")).text == "stopping\n"
        assert (await client.get("/livez")).status_code == 200
    current.assert_awaited_once()
    observer.signals.ready.set.assert_called_with(0)


async def test_login_uses_stdin_and_reports_failure_without_secret(monkeypatch):
    proc = SimpleNamespace(returncode=1, communicate=AsyncMock())
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    secret = SecretStr("fixture-value")
    with pytest.raises(RuntimeError, match="^Codex login failed$"):
        await gateway.api_login(secret, {"HOME": "/home/worker"})
    assert spawn.call_args.args == (gateway.CLI, "login", "--with-api-key")
    assert secret.get_secret_value() not in repr(spawn.call_args)
    proc.communicate.assert_awaited_once_with(b"fixture-value")


async def test_slow_worker_termination_escalates_and_reaps(monkeypatch):
    proc = SimpleNamespace(
        returncode=None, pid=42, wait=AsyncMock(side_effect=[TimeoutError(), 0])
    )
    kill = Mock()
    monkeypatch.setattr(gateway.os, "killpg", kill)
    await gateway.terminate(proc)
    assert kill.call_args_list == [call(42, signal.SIGTERM), call(42, signal.SIGKILL)]
    assert proc.wait.await_count == 2


async def test_launch_failure_removes_private_database_directory(workers, monkeypatch):
    monkeypatch.setattr(
        asyncio,
        "create_subprocess_exec",
        AsyncMock(side_effect=OSError("launch failed")),
    )
    with pytest.raises(OSError, match="launch failed"):
        await workers.launch("test", workers.root / "home")
    assert list(workers.sqlite.iterdir()) == []
    assert not workers.processes
    assert not workers.watchers


async def test_restored_worker_registry_and_exit_signal(workers, monkeypatch):
    exited = asyncio.Event()
    proc = SimpleNamespace(returncode=None, wait=exited.wait)
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setenv("UNRELATED_SECRET", "private")
    profile = gateway.Profile(home_id="b" * 32)
    config = SimpleNamespace(accounts={"one": profile}, auto_reset=False)
    async with AsyncExitStack() as stack:
        await workers.restore({OWNER: config}, stack)
        [account] = workers.accounts
        assert workers.alive(account)
        assert json.loads(gateway.WORKERS.read_text()) == {OWNER: {"one": account.url}}
        env = spawn.call_args.kwargs["env"]
        assert "UNRELATED_SECRET" not in env
        assert env["CODEX_HOME"] == str(account.home)
        assert env["HOME"] == str(account.home)
        assert (
            account.home / "config.toml"
        ).read_bytes() == gateway.CONFIG.read_bytes()
        directory = Path(env["CODEX_SQLITE_HOME"])
        assert directory.parent == workers.sqlite
        assert directory.name.isdecimal()
        proc.returncode = 1
        exited.set()
        await asyncio.wait_for(workers.failed.wait(), 2)
        assert not workers.alive(account)
        await workers.close()
        assert not directory.exists()
        assert not workers.processes
        assert account.home.exists()


async def test_device_exit_removes_only_pending_home(workers, monkeypatch):
    owner_root = gateway.workspace_root(workers.root, OWNER)
    home = owner_root / gateway.SUBSCRIPTIONS_DIR / "pending"
    home.mkdir(parents=True)
    other = home.with_name("existing")
    other.mkdir()
    account = gateway.Account("device", "ws://worker.test", home=home)
    monkeypatch.setattr(workers, "launch", AsyncMock(return_value=account))
    with pytest.raises(OSError, match="Worker exited"):
        await workers.start_device(OWNER, "device", "pending")
    assert not home.exists()
    assert other.is_dir()
    assert not workers.failed.is_set()


@pytest.mark.parametrize(
    "requested_stop,stalled", [(True, False), (False, False), (True, True)]
)
async def test_supervisor_disposes_resources_on_shutdown_or_listener_exit(
    workers, monkeypatch, requested_stop, stalled
):
    main_engine, background_engine = AsyncMock(), AsyncMock()
    monkeypatch.setattr(
        gateway.database, "engine", Mock(side_effect=[main_engine, background_engine])
    )
    monkeypatch.setattr(gateway.database, "wait_current", AsyncMock(return_value={}))
    monkeypatch.setattr(gateway.EncryptionSettings, "from_env", Mock())
    monkeypatch.setattr(gateway, "Workers", Mock(return_value=workers))
    monkeypatch.setattr(gateway.sys, "argv", ["gateway.py", "router"])
    manager = Mock(close=AsyncMock())
    monkeypatch.setattr(subscriptions, "Subscriptions", Mock(return_value=manager))
    router = Mock()
    router.connections.close = AsyncMock()
    monkeypatch.setattr(service, "Router", Mock(return_value=router))
    monkeypatch.setattr(workspace, "workspace_app", Mock(return_value=Mock()))
    handlers = {}
    monkeypatch.setattr(
        asyncio.get_running_loop(), "add_signal_handler", handlers.__setitem__
    )
    refresh_stopped = asyncio.Event()

    async def background(*args):
        try:
            await asyncio.Event().wait()
        finally:
            refresh_stopped.set()

    monkeypatch.setattr(private_refresh, "background", background)
    terminated = asyncio.Event()
    retention = SimpleNamespace(returncode=None, wait=terminated.wait)
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=retention)
    )

    async def terminate(proc):
        assert proc is retention
        terminated.set()

    monkeypatch.setattr(gateway, "terminate", terminate)
    listeners = []
    stopped = asyncio.Event()
    wait = asyncio.wait

    async def short_grace(tasks, **options):
        if options.get("timeout") == 13:
            options["timeout"] = 0.01
        return await wait(tasks, **options)

    if stalled:
        monkeypatch.setattr(asyncio, "wait", short_grace)

    async def serve(server):
        listeners.append(server)
        if requested_stop:
            handlers[signal.SIGTERM]()
        if stalled and server.config.port == 4501:
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    monkeypatch.setattr(gateway.Server, "serve", serve)
    async with asyncio.timeout(3):
        if requested_stop:
            await gateway.main()
        else:
            with pytest.raises(RuntimeError, match="Listener or Codex worker stopped"):
                await gateway.main()
    assert {s.config.port for s in listeners} == {4501, 4502}
    assert all(s.should_exit for s in listeners)
    assert stopped.is_set() is stalled
    assert refresh_stopped.is_set()
    assert workers.failed.is_set()
    router.jobs.stop.assert_called_once()
    router.connections.close.assert_awaited_once()
    manager.close.assert_awaited_once()
    main_engine.dispose.assert_awaited_once()
    background_engine.dispose.assert_awaited_once()


@pytest.mark.parametrize("valid", [True, False])
async def test_device_login_only_executes_for_operator_subscription(
    workers, monkeypatch, valid
):
    engine = AsyncMock()
    monkeypatch.setattr(gateway.database, "engine", Mock(return_value=engine))
    monkeypatch.setattr(gateway.database, "require_current", AsyncMock())
    profile = gateway.Profile(home_id=None if valid else "b" * 32)
    configs = {OWNER: SimpleNamespace(accounts={"one": profile})}
    monkeypatch.setattr(
        gateway.database, "worker_configs", AsyncMock(return_value=configs)
    )
    monkeypatch.setattr(gateway.EncryptionSettings, "from_env", Mock())
    monkeypatch.setattr(
        gateway.sys, "argv", ["gateway.py", "device-login", OWNER, "one"]
    )
    monkeypatch.setenv("CODEX_HOME", str(workers.root))
    execute = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(gateway.os, "execve", execute)
    if valid:
        with pytest.raises(SystemExit):
            await gateway.main()
        cli, args, env = execute.call_args.args
        assert args == [cli, "login", "--device-auth"]
        assert Path(env["HOME"]) == gateway.workspace_root(workers.root, OWNER) / "one"
    else:
        with pytest.raises(ValueError, match="Unknown workspace subscription account"):
            await gateway.main()
        execute.assert_not_called()
    engine.dispose.assert_awaited_once()


async def test_readiness_recovers_after_database_and_worker_failures(monkeypatch):
    current = AsyncMock(side_effect=[RuntimeError(), OSError(), None, None])
    monkeypatch.setattr(gateway.database, "require_current", current)
    account = gateway.Account("worker", "ws://worker.test")
    app = gateway.health([account], Mock())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://health.test"
    ) as client:
        probe = AsyncMock(
            side_effect=[httpx.ConnectError("offline"), httpx.Response(200)]
        )
        worker_client = AsyncMock()
        worker_client.__aenter__.return_value.get = probe
        monkeypatch.setattr(httpx, "AsyncClient", Mock(return_value=worker_client))
        for expected in (503, 503, 503, 200):
            assert (await client.get("/readyz")).status_code == expected
        assert probe.await_count == 2


async def test_device_waits_for_ready_before_publication(workers, monkeypatch):
    account = gateway.Account("worker", "ws://worker.test")
    monkeypatch.setattr(workers, "launch", AsyncMock(return_value=account))
    monkeypatch.setattr(workers, "alive", Mock(return_value=True))
    client = AsyncMock()
    probe = AsyncMock(
        side_effect=[
            httpx.ConnectError("starting"),
            httpx.Response(503),
            httpx.Response(200),
        ]
    )
    client.__aenter__.return_value.get = probe
    monkeypatch.setattr(httpx, "AsyncClient", Mock(return_value=client))
    assert await workers.start_device(OWNER, "worker", "pending") is account
    assert probe.await_count == 3
    assert not workers.accounts
    assert not gateway.WORKERS.exists()
    await workers.replace(OWNER, "worker", account, False)
    assert json.loads(gateway.WORKERS.read_text()) == {OWNER: {"worker": account.url}}
    await workers.replace(OWNER, "worker", None, False)
    assert json.loads(gateway.WORKERS.read_text()) == {}


@pytest.mark.parametrize("saturated", [True, False])
def test_websocket_denials_release_capacity_before_accept(monkeypatch, saturated):
    settings = gateway.Settings(
        accounts={"one": {}}, projects={"test": {"codex": True}}
    )
    slots = asyncio.Semaphore(0 if saturated else 1)
    pool = AsyncMock()
    account = gateway.Account("one", "ws://worker.test")
    account.active = 1
    pool.acquire.return_value = account
    connect = Mock(side_effect=OSError("worker unavailable"))
    monkeypatch.setattr(gateway, "connect", connect)
    api = gateway.gateway(settings, pool)

    async def authorized(scope, receive, send):
        scope.update(router_project="test", admission=SimpleNamespace(websockets=slots))
        await api(scope, receive, send)

    with (
        TestClient(authorized) as client,
        pytest.raises(WebSocketDenialResponse) as denied,
        client.websocket_connect("/"),
    ):
        pytest.fail("Connection accepted without an available worker")
    assert denied.value.status_code == 503
    assert slots.locked() is saturated
    if saturated:
        pool.acquire.assert_not_awaited()
        connect.assert_not_called()
    else:
        pool.acquire.assert_awaited_once_with("one")
        connect.assert_called_once()
        assert account.active == 0
