"""Serve only the Next.js export's public pages and compiled assets."""

import base64
import hashlib
import re
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles


def mount_pages(api, require):
    root = Path(__file__).parent / "web"
    if not root.exists():
        root = Path(__file__).resolve().parents[2] / "frontend" / "out"
    if (root / "_next").is_dir():
        api.mount("/_next", StaticFiles(directory=root / "_next"), name="next")

    def page(slug):
        def render(request: Request):
            if slug != "index":
                try:
                    require(request)
                except HTTPException as exc:
                    if exc.status_code != 401:
                        raise
                    return RedirectResponse(
                        "/", 303, headers={"Cache-Control": "no-store"}
                    )
            path = root / (slug + ".html")
            if not path.is_file():
                raise HTTPException(503, "Frontend build unavailable")
            html = path.read_text()
            hashes = " ".join(
                "'sha256-"
                + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
                + "'"
                for body in re.findall(r"<script[^>]*>(.*?)</script>", html, re.DOTALL)
                if body
            )
            return HTMLResponse(
                html,
                headers={
                    "Content-Security-Policy": f"default-src 'none'; script-src 'self' {hashes}; connect-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                },
            )

        return render

    @api.get("/register", include_in_schema=False)
    def registration_link():
        return RedirectResponse("/", 303)

    api.add_api_route("/", page("index"), methods=["GET"], include_in_schema=False)
    api.add_api_route(
        "/providers", page("providers"), methods=["GET"], include_in_schema=False
    )
    for url, template in (
        ("/monitoring", "monitoring"),
        ("/monitoring/requests", "monitoring/requests"),
        ("/monitoring/requests/{trace_id}", "monitoring/requests/record"),
    ):
        api.add_api_route(url, page(template), methods=["GET"], include_in_schema=False)
    for section in ("providers/connections", "pools", "routes", "models", "tokens"):
        for route, template in (
            ("", ""),
            ("/add", "/add"),
            ("/{identifier}", "/record"),
            ("/{identifier}/edit", "/record/edit"),
        ):
            # Resolve only fixed export paths. IDs are matched against the
            # signed-in workspace by the page and never become file paths.
            api.add_api_route(
                "/" + section + route,
                page(section + template),
                methods=["GET"],
                include_in_schema=False,
            )
