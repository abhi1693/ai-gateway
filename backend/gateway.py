"""One supervisor, one Codex process per account and one upstream per client."""

import asyncio
import contextlib
import gc
import json
import os
import shutil
import signal
import sys
import tempfile
from asyncio.subprocess import Process
from collections.abc import Awaitable, Callable, Collection, Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
import uvicorn
from api import console
from concurrency.async_work import TLS, complete, decode, encode, file_io
from config.settings import EncryptionSettings, Profile, RuntimeSettings, Settings
from costs import messages as cost_messages
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse
from inference import completions
from inference.pool import CONSUME, Account, Pool
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from storage import database
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from catalog import WORKERS, worker_url

if TYPE_CHECKING:
    from costs.socket import Socket
    from model_registry.resolve import Binding
    from observability.telemetry import Observer
    from websockets.asyncio.client import ClientConnection

TURN_START = "turn/start"
THREAD_START = "thread/start"
SUBSCRIPTIONS_DIR = ".subscriptions"

CLI = "/usr/local/bin/codex"
CONFIG = Path(__file__).with_name("config.toml")
MAX_SIZE = 32 * 1024**2
METHODS = {
    "initialize",
    "initialized",
    "account/read",
    "account/rateLimits/read",
    "config/read",
    "model/list",
    THREAD_START,
    "thread/unsubscribe",
    TURN_START,
    "turn/interrupt",
    "currentTime/read",
}


def app() -> FastAPI:
    return FastAPI(title="AI Gateway", openapi_url=None, docs_url=None, redoc_url=None)


def health(
    accounts: Collection[Account],
    engine: AsyncEngine,
    stopping: asyncio.Event | None = None,
    observer: "Observer | None" = None,
) -> FastAPI:
    api = app()
    pending: asyncio.Task[bool] | None = None
    if observer:
        observer.mount(api)

    async def check() -> bool:
        try:
            await database.require_current(engine)
        except (SQLAlchemyError, RuntimeError):
            return False
        if not accounts:
            # Local readiness never makes a billable call or depends on an external model.
            return True
        async with httpx.AsyncClient(timeout=2, trust_env=False, verify=TLS) as client:

            async def probe(a: Account) -> bool:
                try:
                    return (
                        await client.get(a.url.replace("ws:", "http:") + "/readyz")
                    ).is_success
                except httpx.HTTPError:
                    return False

            async with asyncio.timeout(2.5):
                return any(await asyncio.gather(*(probe(a) for a in accounts)))

    @api.get("/livez")
    async def live() -> PlainTextResponse:
        # A transient database or provider outage should not kill active turns.
        return PlainTextResponse("live\n", headers={"Cache-Control": "no-store"})

    @api.get("/readyz")
    async def ready() -> PlainTextResponse:
        nonlocal pending
        if stopping is not None and stopping.is_set():
            if observer:
                observer.signals.ready.set(0)
            return PlainTextResponse(
                "stopping\n", 503, headers={"Cache-Control": "no-store"}
            )
        if pending is None or pending.done():
            pending = asyncio.create_task(check())
        try:
            # Bound the HTTP probe without spawning a second database query
            # while the previous connection is still timing out.
            ok = await asyncio.wait_for(asyncio.shield(pending), 3)
            if stopping is not None and stopping.is_set():
                ok = False
        except OSError:
            ok = False
        if observer:
            observer.signals.ready.set(int(ok))
        return PlainTextResponse(
            "ready\n" if ok else "unavailable\n",
            200 if ok else 503,
            headers={"Cache-Control": "no-store"},
        )

    return api


async def relay(
    client: WebSocket,
    upstream: "ClientConnection",
    pool: Pool | None,
    account: Account,
    pin: str | None,
    blocked: Collection[str] = (),
    *,
    costs: "Socket | None" = None,
    quota_caps: dict[str, int] | None = None,
) -> None:
    listings: set[str | int | None] = set()
    valid = getattr(client, "scope", {}).get("router_valid")
    threads: set[str] = set()
    starts: dict[str | int, str | None] = {}

    async def inbound() -> None:
        async for raw in client.iter_text():
            if valid and not await valid():
                return
            msg = await decode(raw)
            if not isinstance(msg, dict):
                raise TypeError
            method = msg.get("method")
            params = msg.get("params")
            client_tools = isinstance(params, dict) and any(
                k in params for k in ("dynamicTools", "toolOutput")
            )
            if (
                client_tools
                or method == CONSUME
                or (pool and "method" in msg and method not in METHODS)
            ):
                await client.send_json(
                    {
                        "id": msg.get("id"),
                        "error": {"code": -32601, "message": "Method disabled"},
                    }
                )
                continue
            if blocked:
                params = msg.get("params") or {}
                if method == "model/list":
                    listings.add(msg.get("id"))
                if method in (THREAD_START, TURN_START) and (
                    params.get("model") in blocked
                    or (method == THREAD_START and not params.get("model"))
                    or params.get("config", {}).get("model") in blocked
                ):
                    await client.send_json(
                        {
                            "id": msg.get("id"),
                            "error": {
                                "code": -32602,
                                "message": "Explicit enabled model required",
                            },
                        }
                    )
                    continue
                if method == THREAD_START:
                    params["allowProviderModelFallback"] = False
                    raw = await encode(msg, len(raw))
            if pool and method == THREAD_START:
                if msg.get("id") is None:
                    raise ValueError("Missing request ID")
                starts[msg["id"]] = (params or {}).get("model")
            if pool and method in (
                TURN_START,
                "turn/interrupt",
                "thread/unsubscribe",
            ):
                params = msg.get("params") or {}
                if (
                    not isinstance(params, dict)
                    or params.get("threadId") not in threads
                ):
                    await client.send_json(
                        {
                            "id": msg.get("id"),
                            "error": {"code": -32602, "message": "Unknown thread"},
                        }
                    )
                    continue
                if (
                    method == TURN_START
                    and quota_caps
                    and (delay := await account.budget_delay(quota_caps))
                ):
                    await client.send_json(
                        {
                            "id": msg.get("id"),
                            "error": {
                                "code": -32000,
                                "message": f"Subscription budget reached or usage unavailable. Retry in {delay}s.",
                            },
                        }
                    )
                    continue
                if (
                    method == TURN_START
                    and msg.get("id") is not None
                    and isinstance(params.get("input"), list)
                    and params["input"]
                ):
                    if not quota_caps:
                        await pool.before_turn(
                            account, pin, meter=client.scope.get("token_meter")
                        )
                    if valid and not await valid():
                        return
                if method == TURN_START and costs:
                    if (
                        msg.get("id") is None
                        or not isinstance(params.get("input"), list)
                        or not params["input"]
                    ):
                        raise ValueError("Missing turn input")
                    if reason := await costs.start(params, msg["id"]):
                        block = getattr(costs.meter, "cost_denial", None)
                        info = (
                            cost_messages.explanation(
                                reason, block.cost_reason, block.reset_at
                            )
                            if block
                            else {}
                        )
                        error = {"code": -32602, "message": info.pop("message", reason)}
                        if reason in ("cost_unbounded", "cost_budget_exhausted"):
                            error["data"] = {"code": reason, **info}
                        await client.send_json({"id": msg["id"], "error": error})
                        continue
            await upstream.send(raw)

    async def outbound() -> None:
        async for raw in upstream:
            if pool:
                reply = await decode(raw)
                if not isinstance(reply, dict):
                    raise TypeError("Invalid worker message")
                if reply.get("method") == "item/tool/call":
                    raise ValueError("Unsupported client request")
                if "method" not in reply and reply.get("id") in listings:
                    listings.discard(reply["id"])
                    result = reply.get("result") or {}
                    if "data" in result:
                        result["data"] = [
                            m
                            for m in result["data"]
                            if m.get("model", m.get("id")) not in blocked
                        ]
                        raw = await encode(reply, len(raw))
                if reply.get("method") == "account/rateLimits/updated":
                    account.checked = 0
                if reply.get("method") == "turn/started":
                    console.signal("socket", "turn_started")
                if reply.get("method") == "turn/completed":
                    if quota_caps:
                        account.checked = account.usage_until = 0
                    turn = (reply.get("params") or {}).get("turn") or {}
                    result = turn.get("status")
                    console.signal(
                        "socket",
                        (
                            "turn_" + result
                            if result in ("completed", "failed", "interrupted")
                            else "turn_ended"
                        ),
                    )
                if "method" not in reply and reply.get("id") in starts:
                    model = starts.pop(reply["id"])
                    thread = (reply.get("result") or {}).get("thread", {})
                    thread_id = thread.get("id")
                    if isinstance(thread_id, str) and thread_id:
                        threads.add(thread_id)
                        if costs:
                            selected = reply["result"].get("model") or model
                            if selected is None:
                                costs.models.pop(thread_id, None)
                            elif isinstance(selected, str):
                                costs.models[thread_id] = selected
                            else:
                                raise TypeError("Invalid thread model")
                if costs:
                    await costs.handle(reply)
            await client.send_text(raw if isinstance(raw, str) else raw.decode())

    tasks = [asyncio.create_task(inbound()), asyncio.create_task(outbound())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        if costs:
            await complete(costs.close())
        for result in results:
            if isinstance(result, Exception):
                raise result


def gateway(
    cfg: Settings,
    pool: Pool | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    disabled: dict[str, list[str]] | None = None,
    keys: dict[str, str | Callable[[], Awaitable[dict[str, str]]]] | None = None,
    registered: "dict[str, Binding] | None" = None,
) -> FastAPI:
    api = app()
    completions.install(
        api, cfg, pool, transport, disabled=disabled, keys=keys, registered=registered
    )
    if not pool:
        return api
    slots = asyncio.Semaphore(64)

    @api.websocket("/")
    async def websocket(ws: WebSocket) -> None:
        project = ws.scope.get("router_project")
        if project is None or not cfg.projects[project].codex:
            await ws.send_denial_response(PlainTextResponse("", 401))
            return
        pin = cfg.projects[project].pin
        try:
            routes = cfg.routing_targets(
                [pin] if pin else list(cfg.accounts),
                ws.headers.getlist("x-ai-provider"),
            )
        except ValueError:
            await ws.send_denial_response(PlainTextResponse("", 404))
            return
        if len(set(routes.values())) != 1:
            await ws.send_denial_response(
                PlainTextResponse("Select a provider account with X-AI-Provider", 409)
            )
            return
        pin = next(iter(routes))
        capacity = ws.scope.get("admission", None)
        ws_slots = capacity.websockets if capacity else slots
        if ws_slots.locked():
            await ws.send_denial_response(PlainTextResponse("", 503))
            return
        async with ws_slots:
            caps = cfg.accounts[pin].quota_caps
            if caps and (delay := await pool.budget_delay(pin, caps)):
                await ws.send_denial_response(
                    PlainTextResponse(
                        "Subscription budget reached or usage unavailable",
                        429,
                        headers={"Retry-After": str(delay)},
                    )
                )
                return
            account = await pool.acquire(pin)
            if account is None:
                await ws.send_denial_response(PlainTextResponse("", 503))
                return
            accepted = False
            try:
                async with connect(
                    account.url,
                    proxy=None,
                    max_size=MAX_SIZE,
                    open_timeout=4,
                    close_timeout=1,
                ) as upstream:
                    await ws.accept()
                    accepted = True
                    from costs.socket import Socket

                    meter = ws.scope.get("token_meter")
                    costs = (
                        Socket(
                            meter,
                            (registered or {}).get(account.name),
                            account,
                        )
                        if meter
                        else None
                    )
                    await relay(
                        ws,
                        upstream,
                        pool,
                        account,
                        pin,
                        (disabled or {}).get(account.name, []),
                        costs=costs,
                        quota_caps=caps,
                    )
            except (
                OSError,
                WebSocketException,
                WebSocketDisconnect,
                SQLAlchemyError,
                ValueError,
                TypeError,
            ):
                if not accepted:
                    await ws.send_denial_response(PlainTextResponse("", 503))
            finally:
                account.active -= 1
                if accepted:
                    with contextlib.suppress(
                        RuntimeError, OSError, WebSocketDisconnect
                    ):
                        await ws.close()

    return api


class Server(uvicorn.Server):
    # The supervisor coordinates shutdown across both listeners.
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def listener(api: FastAPI, port: int) -> Server:
    return Server(
        uvicorn.Config(
            api,
            host="0.0.0.0",
            port=port,
            ws="websockets-sansio",
            ws_max_size=MAX_SIZE,
            proxy_headers=False,
            access_log=False,
            # Both listeners must use the same filtered application handler.
            log_config=None,
            timeout_graceful_shutdown=10,
        )
    )


def configure(home: Path) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as f:
        f.write(CONFIG.read_bytes())
    os.replace(f.name, home / "config.toml")


def child_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "CODEX_HOME": str(home),
        "RUST_LOG": RuntimeSettings().rust_log,
        "NO_UPDATE_NOTIFIER": "1",
    }


async def api_login(secret: SecretStr, env: dict[str, str]) -> None:
    proc = await asyncio.create_subprocess_exec(
        CLI,
        "login",
        "--with-api-key",
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(15):
            await proc.communicate(secret.get_secret_value().encode())
        if proc.returncode:
            raise RuntimeError("Codex login failed")
    finally:
        await terminate(proc)


def workspace_root(root: Path, owner: str) -> Path:
    if len(owner) != 32 or any(c not in "0123456789abcdef" for c in owner):
        raise ValueError("Invalid workspace ID")
    return root / ".workspaces" / owner


def account_home(root: Path, owner: str, name: str, profile: Profile) -> Path:
    base = workspace_root(root, owner)
    return (
        base / SUBSCRIPTIONS_DIR / profile.home_id if profile.home_id else base / name
    )


async def terminate(proc: Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()


async def remove_directory(path: Path) -> None:
    await file_io(shutil.rmtree, path, True)


class Workers:
    """Keep pending logins outside the serving pools until approval."""

    def __init__(self, root: Path, engine: AsyncEngine) -> None:
        self.engine = engine
        self.root = root
        self.accounts: list[Account] = []
        self.pools: dict[str, Pool] = {}
        self.processes: dict[Account, tuple[Process, Path]] = {}
        self.watchers: set[asyncio.Task[None]] = set()
        self.failed = asyncio.Event()
        self.publication = asyncio.Lock()
        self.index = 0
        self.sqlite = Path("/run/codex/workers")

    def alive(self, account: Account) -> bool:
        return (
            account in self.processes and self.processes[account][0].returncode is None
        )

    async def watch(self, account: Account, proc: Process) -> None:
        await proc.wait()
        if account in self.accounts:
            self.failed.set()

    async def launch(self, name: str, home: Path, api: bool = False) -> Account:
        await complete(file_io(configure, home))
        env = child_env(home)
        url = worker_url(self.index)
        self.index += 1
        account = Account(name, url, api, home)
        # The runtime volume can outlive the supervisor. Retention scans numeric names.
        directory = self.sqlite / str(uuid4().int)
        await complete(file_io(directory.mkdir, mode=0o700, parents=True))
        env["CODEX_SQLITE_HOME"] = str(directory)
        try:
            proc = await asyncio.create_subprocess_exec(
                CLI,
                "app-server",
                "--listen",
                url,
                env=env,
                start_new_session=True,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except BaseException:
            await remove_directory(directory)
            raise
        self.processes[account] = (proc, directory)
        task = asyncio.create_task(self.watch(account, proc))
        self.watchers.add(task)
        task.add_done_callback(self.watchers.discard)
        return account

    async def start_device(self, owner: str, name: str, home_id: str) -> Account:
        home = workspace_root(self.root, owner) / SUBSCRIPTIONS_DIR / home_id
        account = None
        try:
            account = await self.launch(name, home)
            async with httpx.AsyncClient(
                timeout=2, trust_env=False, verify=TLS
            ) as client:
                while self.alive(account):
                    try:
                        if (
                            await client.get(
                                account.url.replace("ws:", "http:") + "/readyz"
                            )
                        ).is_success:
                            return account
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.15)
                raise OSError("Worker exited")
        except BaseException:
            if account:
                await self.stop(account)
            await remove_directory(home)
            raise

    async def publish(self) -> None:
        async with self.publication:
            registry = {
                owner: {a.name: a.url for a in pool.accounts}
                for owner, pool in self.pools.items()
            }

            def write() -> None:
                path = WORKERS.with_suffix(".tmp")
                path.write_text(json.dumps(registry))
                path.replace(WORKERS)

            await complete(file_io(write))

    async def restore(
        self, configs: dict[str, Settings], stack: contextlib.AsyncExitStack
    ) -> None:
        for owner, cfg in configs.items():
            base = workspace_root(self.root, owner)
            await file_io(base.mkdir, mode=0o700, parents=True, exist_ok=True)
            members = []
            for name, profile in cfg.accounts.items():
                api = profile.auth == "api"
                if api:
                    home = Path(await file_io(tempfile.mkdtemp, dir="/run/codex"))
                    stack.push_async_callback(remove_directory, home)
                    await file_io(configure, home)
                    await api_login(
                        database.account_key(owner, name, profile),
                        child_env(home),
                    )
                else:
                    home = account_home(self.root, owner, name, profile)
                account = await self.launch(name, home, api)
                self.accounts.append(account)
                members.append(account)
            self.pools[owner] = Pool(
                members, database.ResetLedger(self.engine, owner), cfg.auto_reset
            )
        if self.accounts:
            await self.publish()

    async def replace(
        self, owner: str, name: str, new: Account | None, auto_reset: bool
    ) -> None:
        pool = self.pools.get(owner)
        if pool is None:
            pool = Pool([], database.ResetLedger(self.engine, owner), auto_reset)
        old = next((a for a in pool.accounts if a.name == name), None)
        if old:
            pool.accounts.remove(old)
            self.accounts.remove(old)
        if new:
            pool.accounts.append(new)
            self.accounts.append(new)
        if pool.accounts:
            self.pools[owner] = pool
        else:
            self.pools.pop(owner, None)
        await self.publish()
        if old:
            await self.stop(old)
            if (
                old.home is not None
                and old.home.parent
                == workspace_root(self.root, owner) / SUBSCRIPTIONS_DIR
            ):
                await remove_directory(old.home)

    async def stop(self, account: Account) -> None:
        if account in self.processes:
            proc, directory = self.processes.pop(account)
            await terminate(proc)
            await remove_directory(directory)

    async def close(self) -> None:
        self.accounts.clear()
        await asyncio.gather(*(self.stop(a) for a in self.processes))
        await asyncio.gather(*self.watchers, return_exceptions=True)


async def run(stack: contextlib.AsyncExitStack) -> None:
    from api.subscriptions import Subscriptions
    from api.workspace import workspace_app
    from inference.service import Router

    runtime = RuntimeSettings()
    EncryptionSettings.from_env()
    root = Path(runtime.codex_home)
    engine = database.engine()
    stack.push_async_callback(engine.dispose)
    if sys.argv[1] == "device-login":
        await database.require_current(engine)
        configs = await database.worker_configs(engine)
        owner, name = sys.argv[2:]
        cfg = configs.get(owner)
        if (
            not cfg
            or name not in cfg.accounts
            or cfg.accounts[name].auth != "chatgpt"
            or cfg.accounts[name].home_id
        ):
            raise ValueError("Unknown workspace subscription account")
        home = account_home(root, owner, name, cfg.accounts[name])
        await complete(file_io(configure, home))
        os.execve(CLI, [CLI, "login", "--device-auth"], child_env(home))

    configs = await database.wait_current(engine, load=database.worker_configs)
    workers = Workers(root, engine)
    subscriptions = Subscriptions(engine, workers)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    tasks: list[asyncio.Task[int | bool | None]] = []
    servers = []
    retention = None
    refresh_task = None
    router = None
    try:
        await workers.restore(configs, stack)
        # Queue housekeeping, monitoring and inventory must leave room for
        # inference. The actual queued call uses the normal admission pool.
        background_engine = database.engine(
            pool_size=2, max_overflow=database.BACKGROUND_CONNECTIONS - 2
        )
        stack.push_async_callback(background_engine.dispose)
        router = Router(engine, workers.pools, background_engine=background_engine)
        api = workspace_app(
            engine, pools=workers.pools, subscriptions=subscriptions, router=router
        )
        api.mount("/", router)
        console.log.info("AI Gateway listening on port 4501")
        servers = [
            listener(api, 4501),
            listener(
                health(
                    workers.accounts,
                    engine=engine,
                    stopping=stop,
                    observer=api.state.observer,
                ),
                4502,
            ),
        ]
        if await file_io(workers.sqlite.parent.is_dir):
            await file_io(workers.sqlite.mkdir, mode=0o700, exist_ok=True)
            retention = await asyncio.create_subprocess_exec(
                "/usr/local/bin/node",
                "/opt/codex/codex-log-retention.cjs",
                str(workers.sqlite),
                env=child_env(root),
                start_new_session=True,
            )
            tasks.append(asyncio.create_task(retention.wait()))
        from catalog_sync.private_refresh import background

        refresh_task = asyncio.create_task(
            background(background_engine, workers.pools, api.state.observer.signals)
        )
        tasks.append(refresh_task)
        tasks.extend(asyncio.create_task(s.serve()) for s in servers)
        tasks.extend(
            [
                asyncio.create_task(stop.wait()),
                asyncio.create_task(workers.failed.wait()),
            ]
        )
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if not stop.is_set():
            raise RuntimeError("Listener or Codex worker stopped")
    finally:
        console.log.info("Stopping AI Gateway")
        stop.set()
        if router:
            router.jobs.stop()
        if refresh_task:
            refresh_task.cancel()
        for server in servers:
            server.should_exit = True
        if retention:
            await terminate(retention)
        workers.failed.set()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=13)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if router:
            await router.connections.close()
        await subscriptions.close()
        await workers.close()


async def main() -> None:
    async with contextlib.AsyncExitStack() as stack:
        await run(stack)


def prepare_router_gc() -> None:
    """Exclude the process-lifetime import graph from recurring full collections."""
    # Run once before creating the loop, pools, workspace apps or request state.
    # Clear unreachable import cycles first. New objects remain collectible.
    gc.collect()
    gc.freeze()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "router":
        prepare_router_gc()
    console.configure()
    asyncio.run(main())
