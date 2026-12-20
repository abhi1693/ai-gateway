"""Run a compiled workspace against an ephemeral server and synthetic identity provider."""

import asyncio
import socket

import httpx
import uvicorn
from service import Router
from test_workspace import ISSUER, IdP, Login
from workspace import workspace_app


async def run_browser(
    storage,
    monkeypatch,
    allowed_endpoints,
    handler,
    check_browser,
    *,
    host="127.0.0.1",
    setup=None,
):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "false")
    with socket.socket() as sock:
        sock.bind((host, 0))
        origin = f"http://{host}:{sock.getsockname()[1]}"
        idp = IdP()

        def authorize(request):
            if request.url.host == "login.test":
                return idp(request)
            return handler(request)

        router = Router(storage, transport=httpx.MockTransport(handler))
        app = workspace_app(
            storage,
            Login(
                issuer=ISSUER,
                origin=origin,
                client_id="browser",
                allowed_endpoints=allowed_endpoints,
            ),
            httpx.MockTransport(authorize),
            router=router,
        )
        if setup:
            setup(app, idp)
        app.mount("/", router)
        server = uvicorn.Server(
            uvicorn.Config(app, ws="none", access_log=False, log_level="error")
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    assert not task.done()
                    await asyncio.sleep(0.01)
            await asyncio.to_thread(check_browser, origin, idp)
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)
