"""Serve only the Next.js export's public pages and compiled assets."""

import base64
import hashlib
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING

from concurrency.async_work import file_io
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from identity.auth import SessionDependency

# Select the immutable static export once at import, before starting the server.
ROOT = Path(
    os.environ.get(
        "WEB_DIRECTORY",
        str(Path(__file__).resolve().parents[2] / "frontend" / "out"),
    )
)
ASSETS = ROOT / "_next" if (ROOT / "_next").is_dir() else None


class InlineScripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.bodies: list[str] = []
        self.current: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.current = []

    def handle_data(self, data: str) -> None:
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.current is not None:
            body = "".join(self.current)
            if body:
                self.bodies.append(body)
            self.current = None


def inline_scripts(html: str) -> list[str]:
    parser = InlineScripts()
    parser.feed(html)
    return parser.bodies


def mount_pages(
    api: FastAPI, account: "SessionDependency", require: "SessionDependency"
) -> None:
    if ASSETS is not None:
        api.mount("/_next", StaticFiles(directory=ASSETS, check_dir=False), name="next")

    def page(slug: str) -> "Callable[[Request], Awaitable[Response]]":
        async def render(request: Request) -> Response:
            if "job_id" in request.path_params and not re.fullmatch(
                r"[a-f0-9]{32}", request.path_params["job_id"]
            ):
                raise HTTPException(404, "Job not found")
            if slug != "index":
                try:
                    await (
                        require(request)
                        if "workspace_id" in request.path_params
                        else account(request)
                    )
                except HTTPException as exc:
                    if exc.status_code != 401:
                        raise
                    return RedirectResponse(
                        "/", 303, headers={"Cache-Control": "no-store"}
                    )
            return await file_io(read)

        def read() -> HTMLResponse:
            path = ROOT / (slug + ".html")
            if not path.is_file():
                raise HTTPException(503, "Frontend build unavailable")
            html = path.read_text()
            hashes = " ".join(
                "'sha256-"
                + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
                + "'"
                for body in inline_scripts(html)
            )
            return HTMLResponse(
                html,
                headers={
                    "Content-Security-Policy": f"default-src 'none'; script-src 'self' {hashes}; connect-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src data: blob:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                },
            )

        return render

    @api.get("/register", include_in_schema=False)
    async def registration_link() -> RedirectResponse:
        return RedirectResponse("/", 303)

    api.add_api_route("/", page("index"), methods=["GET"], include_in_schema=False)
    for section in (
        "workspaces",
        "profile",
        "activity",
        "logs",
        "budgets",
        "caching",
        "providers",
        "models",
    ):
        api.add_api_route(
            "/account/" + section,
            page("account/" + section),
            methods=["GET"],
            include_in_schema=False,
        )
    api.add_api_route(
        "/account/logs/{trace_id}",
        page("account/logs/record"),
        methods=["GET"],
        include_in_schema=False,
    )
    prefix = "/w/{workspace_id}"
    for url, template in (
        ("/overview", "overview"),
        ("/playground", "playground"),
        ("/logs", "logs"),
        ("/jobs", "jobs"),
        ("/budgets", "budgets"),
        ("/caching/defaults", "caching/defaults"),
        ("/jobs/{job_id}", "jobs/record"),
        ("/logs/{trace_id}", "logs/record"),
    ):
        api.add_api_route(
            prefix + url, page(template), methods=["GET"], include_in_schema=False
        )
    for section in ("providers/connections", "aliases", "models", "tokens", "caching"):
        for route, template in (
            ("", ""),
            ("/add", "/add"),
            ("/{identifier}", "/record"),
            ("/{identifier}/edit", "/record/edit"),
        ):
            # Resolve only fixed export paths. IDs are matched against the
            # signed-in workspace by the page and never become file paths.
            api.add_api_route(
                prefix + "/" + section + route,
                page(section + template),
                methods=["GET"],
                include_in_schema=False,
            )

    for route, template in (
        ("/account/providers/{identifier}", "account/providers/record"),
        ("/account/models/{identifier}", "account/models/record"),
        (prefix + "/providers", "providers"),
        (prefix + "/providers/{identifier}", "providers/record"),
        (prefix + "/models/catalog/{identifier}", "models/catalog/record"),
    ):
        api.add_api_route(
            route, page(template), methods=["GET"], include_in_schema=False
        )
