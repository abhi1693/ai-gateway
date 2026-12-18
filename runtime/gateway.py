"""One supervisor, one Codex process per account and one upstream per client."""

import asyncio
import contextlib
import hmac
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse
from pool import CONSUME, Account, Pool
from settings import Settings
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

SOCKET = Path("/run/codex/app-server.sock")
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
    "thread/start",
    "thread/unsubscribe",
    "turn/start",
    "turn/interrupt",
    "currentTime/read",
}


def app():
    return FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


def health(accounts, private):
    api = app()
    pending = None

    async def check():
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:

            async def probe(a):
                try:
                    return (
                        await client.get(a.url.replace("ws:", "http:") + "/readyz")
                    ).is_success
                except httpx.HTTPError:
                    return False

            async with asyncio.timeout(2.5):
                if not any(await asyncio.gather(*(probe(a) for a in accounts))):
                    return False
                if private:
                    _, writer = await asyncio.open_unix_connection(SOCKET)
                    writer.close()
                    await writer.wait_closed()
                return True

    @api.get("/readyz")
    async def ready():
        nonlocal pending
        if not pending or pending.done():
            pending = asyncio.create_task(check())
        try:
            ok = await asyncio.shield(pending)
        except OSError:
            ok = False
        return PlainTextResponse(
            "ready\n" if ok else "unavailable\n",
            200 if ok else 503,
            headers={"Cache-Control": "no-store"},
        )

    return api


async def relay(client, upstream, pool, account, pin):
    threads = set()
    starts = set()

    async def inbound():
        async for raw in client.iter_text():
            msg = json.loads(raw)
            if not isinstance(msg, dict):
                raise TypeError
            method = msg.get("method")
            if method == CONSUME or (
                pool and "method" in msg and method not in METHODS
            ):
                await client.send_json(
                    {
                        "id": msg.get("id"),
                        "error": {"code": -32601, "message": "Method disabled"},
                    }
                )
                continue
            if pool and method == "thread/start":
                if msg.get("id") is None:
                    raise ValueError("Missing request ID")
                starts.add(msg["id"])
            if pool and method in (
                "turn/start",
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
                    method == "turn/start"
                    and msg.get("id") is not None
                    and isinstance(params.get("input"), list)
                    and params["input"]
                ):
                    await pool.before_turn(account, pin)
            await upstream.send(raw)

    async def outbound():
        async for raw in upstream:
            if pool:
                reply = json.loads(raw)
                if reply.get("method") == "account/rateLimits/updated":
                    account.checked = 0
                if "method" not in reply and reply.get("id") in starts:
                    starts.remove(reply["id"])
                    thread = (reply.get("result") or {}).get("thread", {})
                    if thread.get("id"):
                        threads.add(thread["id"])
            await client.send_text(raw)

    tasks = [asyncio.create_task(fn()) for fn in (inbound, outbound)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                raise result


def gateway(default, tokens=None, pool=None):
    api = app()
    slots = asyncio.Semaphore(64)

    @api.websocket("/")
    async def websocket(ws: WebSocket):
        pin = None
        if tokens is not None:
            auth = ws.headers.getlist("authorization")
            supplied = auth[0].encode() if len(auth) == 1 else b""
            matches = [
                p for token, p in tokens.items() if hmac.compare_digest(token, supplied)
            ]
            if not matches:
                await ws.send_denial_response(PlainTextResponse("", 401))
                return
            pin = matches[0]
        if slots.locked():
            await ws.send_denial_response(PlainTextResponse("", 503))
            return
        async with slots:
            account = await pool.acquire(pin) if pool else default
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
                    await relay(ws, upstream, pool, account, pin)
            except (
                OSError,
                WebSocketException,
                WebSocketDisconnect,
                ValueError,
                TypeError,
            ):
                if not accepted:
                    await ws.send_denial_response(PlainTextResponse("", 503))
            finally:
                if pool:
                    account.active -= 1
                if accepted:
                    with contextlib.suppress(
                        RuntimeError, OSError, WebSocketDisconnect
                    ):
                        await ws.close()

    return api


class Server(uvicorn.Server):
    # The supervisor coordinates shutdown across all three listeners.
    def capture_signals(self):
        return contextlib.nullcontext()


def listener(api, port, **kw):
    return Server(
        uvicorn.Config(
            api,
            host="0.0.0.0",
            port=port,
            ws="websockets-sansio",
            ws_max_size=MAX_SIZE,
            proxy_headers=False,
            access_log=False,
            timeout_graceful_shutdown=2,
            **kw,
        )
    )


def token(value):
    if not value or len(value.strip()) < 32:
        raise ValueError("Expected at least 32 characters in service token")
    return b"Bearer " + value.strip().encode()


def configure(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as f:
        f.write(CONFIG.read_bytes())
    os.replace(f.name, home / "config.toml")


def child_env(home):
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "CODEX_HOME": str(home),
        "RUST_LOG": os.getenv("RUST_LOG", "warn"),
        "NO_UPDATE_NOTIFIER": "1",
    }


def api_login(key_path, env):
    with open(key_path, "rb") as secret:
        subprocess.run(
            [CLI, "login", "--with-api-key"],
            env=env,
            stdin=secret,
            check=True,
            timeout=15,
        )


async def run(stack):
    root = Path(os.environ["CODEX_HOME"])
    shared = sys.argv[1] != "app-server"
    accounts, children, servers = [], [], []
    tokens, pool, unix = {}, None, None
    if shared:
        cfg = Settings.load(os.getenv("ROUTER_CONFIG", "/etc/codex/router.toml"))
        if sys.argv[1] == "device-login":
            name = sys.argv[2]
            if name not in cfg.accounts:
                raise ValueError("Unknown account")
            home = root / name
            configure(home)
            os.execve(CLI, [CLI, "login", "--device-auth"], child_env(home))
        cert, key = cfg.cert, cfg.key
        if not cert or not key:
            raise ValueError("Router requires TLS")
        for project in cfg.projects.values():
            bearer = token(Path(project.token_file).read_text())
            if bearer in tokens:
                raise ValueError("Duplicate project token")
            tokens[bearer] = project.pin
        for i, (name, profile) in enumerate(cfg.accounts.items()):
            api = profile.auth == "api"
            home = (
                Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/run/codex")))
                if api
                else root / name
            )
            configure(home)
            env = child_env(home)
            # Keep high-volume session databases away from persistent credentials.
            sqlite_dir = Path("/run/codex") / name
            sqlite_dir.mkdir(exist_ok=True, mode=0o700)
            env["CODEX_SQLITE_HOME"] = str(sqlite_dir)
            if api:
                await asyncio.to_thread(api_login, profile.api_key_file, env)
            url = f"ws://127.0.0.1:{4600 + i}"
            accounts.append(Account(name, url, api, home))
            children.append(([CLI, "app-server", "--listen", url], env))
        children.append(
            (
                [
                    "/usr/local/bin/node",
                    "/opt/codex/codex-log-retention.cjs",
                    *(env["CODEX_SQLITE_HOME"] for _, env in children),
                ],
                child_env(root),
            )
        )
        pool = Pool(accounts, root / "resets.sqlite", cfg.auto_reset)
    else:
        configure(root)
        if sys.argv[2:4] != ["--listen", "ws://127.0.0.1:4500"] or any(
            x.startswith("--listen") for x in sys.argv[4:]
        ):
            raise ValueError("Private listener must use loopback port 4500")
        accounts.append(Account("local", sys.argv[3]))
        cert, key = (
            os.getenv("DEVFEED_CODEX_TLS_CERT"),
            os.getenv("DEVFEED_CODEX_TLS_KEY"),
        )
        if cert or key:
            if not cert or not key:
                raise ValueError("Incomplete TLS configuration")
            tokens[token(os.getenv("DEVFEED_CODEX_AUTH_TOKEN"))] = None
        env = child_env(root)
        if "CODEX_SQLITE_HOME" in os.environ:
            env["CODEX_SQLITE_HOME"] = os.environ["CODEX_SQLITE_HOME"]
        children.append(([CLI, *sys.argv[1:]], env))
        SOCKET.unlink(missing_ok=True)
        unix = stack.enter_context(socket.socket(socket.AF_UNIX))
        unix.bind(str(SOCKET))
        stack.callback(SOCKET.unlink, missing_ok=True)
        SOCKET.chmod(0o600)
        servers.append((listener(gateway(accounts[0]), 0), [unix]))
    if cert:
        servers.append(
            (
                listener(
                    gateway(accounts[0], tokens, pool),
                    4501,
                    ssl_certfile=cert,
                    ssl_keyfile=key,
                ),
                None,
            )
        )
    servers.append((listener(health(accounts, not shared), 4502), None))
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    processes = []
    tasks = []
    try:
        for args, env in children:
            proc = await asyncio.create_subprocess_exec(
                *args, env=env, start_new_session=True
            )
            processes.append(proc)
            tasks.append(asyncio.create_task(proc.wait()))
        tasks.extend(
            asyncio.create_task(s.serve(sockets=socks)) for s, socks in servers
        )
        tasks.append(asyncio.create_task(stop.wait()))
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if not stop.is_set():
            raise RuntimeError("Listener or Codex worker stopped")
    finally:
        stop.set()
        for s, _ in servers:
            s.should_exit = True
        for proc in processes:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
        _, pending = await asyncio.wait(tasks, timeout=4) if tasks else (None, [])
        if pending:
            for proc in processes:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            for task in pending:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with contextlib.ExitStack() as stack:
        asyncio.run(run(stack))
