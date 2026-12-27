"""Serve only the Next.js export's public pages and compiled assets."""

import base64
import hashlib
import os
import re
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING

from api.errors import OrganizationRequired
from concurrency.async_work import file_io
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from identity.browser_sessions import COOKIE, cookie

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from identity.auth import Login, SessionDependency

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


def _read_page(slug: str, login: "Login | None" = None) -> HTMLResponse:
    path = ROOT / (slug + ".html")
    if not path.is_file():
        raise HTTPException(503, "Frontend build unavailable")
    html = path.read_text()
    scripts = connections = images = workers = ""
    frames = "'none'"
    if slug in ("index", "register") and login and login.embedded_clerk:
        html = html.replace(
            "</head>",
            f'<link rel="preload" href="{escape(login.issuer)}/npm/@clerk/clerk-js@6/'
            'dist/clerk.browser.js" as="script" crossorigin="anonymous">'
            f'<meta name="clerk-publishable-key" content="{escape(login.client_id)}"></head>',
            1,
        )
        scripts = f" {login.issuer} https://challenges.cloudflare.com"
        workers = " worker-src 'self' blob:;"
        frames = "https://challenges.cloudflare.com " + login.issuer
        connections = f" {login.issuer}"
        images = f" {login.issuer} {login.avatar_origin}"
    elif login and slug not in ("index", "register"):
        images = f" {login.avatar_origin}"
    hashes = " ".join(
        "'sha256-"
        + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        + "'"
        for body in inline_scripts(html)
    )
    return HTMLResponse(
        html,
        headers={
            "Content-Security-Policy": f"default-src 'none'; script-src 'self' {hashes}{scripts};{workers} connect-src 'self'{connections}; style-src 'self' 'unsafe-inline'; img-src 'self' data:{images}; frame-src {frames}; media-src data: blob:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


def _redirect(request: Request, path: str) -> RedirectResponse:
    # A saved invitation can survive an expired session. Never forward a code.
    invitation = request.query_params.get("invitation", "")
    if re.fullmatch("[0-9a-f]{32}", invitation):
        if path.endswith("/workspaces"):
            path = path.removesuffix("workspaces") + "members"
        path += "?invitation=" + invitation
    return RedirectResponse(path, 303, headers={"Cache-Control": "no-store"})


async def _page_redirect(
    request: Request, slug: str, authenticate: "SessionDependency"
) -> RedirectResponse | None:
    # Keep sign-in available before OIDC is configured, including on HTTP
    # installations where the session cookie uses a different name.
    public = slug in ("index", "register")
    if public and not any(
        key in request.cookies for key in (COOKIE, cookie("http://", COOKIE))
    ):
        return None
    if "job_id" in request.path_params and not re.fullmatch(
        r"[a-f0-9]{32}", request.path_params["job_id"]
    ):
        raise HTTPException(404, "Job not found")
    try:
        user = await authenticate(request)
    except OrganizationRequired:
        return None if slug == "onboarding" else _redirect(request, "/onboarding")
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        return None if public else _redirect(request, "/")
    if public or slug == "onboarding":
        return _redirect(request, f"/o/{user['account']}/workspaces")
    return None


def mount_pages(
    api: FastAPI,
    account: "SessionDependency",
    require: "SessionDependency",
    login: "Login | None" = None,
) -> None:
    if ASSETS is not None:
        api.mount("/_next", StaticFiles(directory=ASSETS, check_dir=False), name="next")

    def page(slug: str) -> "Callable[[Request], Awaitable[Response]]":
        async def render(request: Request) -> Response:
            check = require if "workspace_id" in request.path_params else account
            redirect = await _page_redirect(request, slug, check)
            if redirect is not None:
                return redirect
            return await file_io(_read_page, slug, login)

        return render

    api.add_api_route(
        "/register", page("register"), methods=["GET"], include_in_schema=False
    )
    api.add_api_route("/", page("index"), methods=["GET"], include_in_schema=False)
    api.add_api_route(
        "/onboarding", page("onboarding"), methods=["GET"], include_in_schema=False
    )
    org = "/o/{organization_id}"
    for section in (
        "workspaces",
        "members",
        "settings",
        "audit",
        "profile",
        "activity",
        "logs",
        "budgets",
        "caching",
        "providers",
        "models",
    ):
        api.add_api_route(
            org + "/" + section,
            page("account/" + section),
            methods=["GET"],
            include_in_schema=False,
        )
    api.add_api_route(
        org + "/logs/{trace_id}",
        page("account/logs/record"),
        methods=["GET"],
        include_in_schema=False,
    )
    for path, template in (
        (org + "/edit", "account/settings"),
        (org + "/members/add", "account/members"),
        ("/o/add", "account/organizations/add"),
        ("/o/join", "account/organizations/join"),
    ):
        api.add_api_route(
            path,
            page(template),
            methods=["GET"],
            include_in_schema=False,
        )
    prefix = org + "/w/{workspace_id}"
    for collection, template in (
        (org + "/workspaces", "account/workspaces"),
        (org + "/budgets", "account/budgets"),
        (prefix + "/budgets", "budgets"),
    ):
        for action in ("/add", "/{identifier}/edit"):
            api.add_api_route(
                collection + action,
                page(template),
                methods=["GET"],
                include_in_schema=False,
            )
    for url, template in (
        ("/overview", "overview"),
        ("/setup", "setup"),
        ("/playground", "playground"),
        ("/logs", "logs"),
        ("/jobs", "jobs"),
        ("/budgets", "budgets"),
        ("/caching/defaults/edit", "caching/defaults"),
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
        (org + "/providers/{identifier}", "account/providers/record"),
        (org + "/models/{identifier}", "account/models/record"),
        (prefix + "/providers", "providers"),
        (prefix + "/providers/{identifier}", "providers/record"),
        (prefix + "/models/catalog/{identifier}", "models/catalog/record"),
    ):
        api.add_api_route(
            route, page(template), methods=["GET"], include_in_schema=False
        )
