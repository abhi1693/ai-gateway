"""Decide which browser operations each organization role may perform."""

from typing import Literal

Role = Literal["owner", "admin", "member", "billing"]
MANAGERS = frozenset(("owner", "admin"))

_CHATS = "/api/workspace/playground/chats/{chat_id}"
_BUDGETS = ("/api/account/costs/budgets", "/api/workspace/costs/budgets")

# Members use a workspace. Anything that changes its configuration is left out.
MEMBER_WRITES = frozenset(
    (
        ("POST", "/api/workspace/playground/chat"),
        ("POST", "/api/workspace/playground/speech"),
        ("POST", "/api/workspace/playground/transcriptions"),
        ("POST", _CHATS + "/turns/{turn_id}/cancel"),
        ("PATCH", _CHATS),
        ("DELETE", _CHATS),
    )
)
BILLING_WRITES = frozenset(
    grant
    for path in _BUDGETS
    for grant in (("POST", path), ("PUT", path + "/{key}"), ("DELETE", path + "/{key}"))
)
# New API routes are private until their complete route template is granted.
BILLING_READS = frozenset(
    {
        "/api/account",
        "/api/workspace/costs/calls/{key}/adjustments",
        "/api/workspace/costs/statements",
        *(
            f"/api/{scope}/costs{suffix}"
            for scope in ("account", "workspace")
            for suffix in ("", "/calls", "/export", "/budgets")
        ),
    }
)
MEMBER_READS = BILLING_READS | frozenset(
    {
        "/api/account/catalog/local",
        "/api/account/tokens",
        "/api/workspace",
        "/api/workspace/aliases/{name}/report",
        "/api/workspace/jobs",
        "/api/workspace/jobs/{job_id}",
        "/api/workspace/models",
        "/api/workspace/monitoring",
        "/api/workspace/usage",
        "/api/workspace/playground/capabilities",
        "/api/workspace/playground/chats",
        _CHATS,
        "/api/workspace/playground/speech/capabilities",
        "/api/workspace/playground/targets",
        "/api/workspace/providers/{name}/usage",
        *(
            f"/api/{scope}/{path}"
            for scope in ("account", "workspace")
            for path in (
                "activity",
                "caching",
                "catalog",
                "logs",
                "logs/choices",
                "logs/{trace_id}",
            )
        ),
    }
)


def permits(role: str, method: str, path: str | None) -> bool:
    """Match the route template. An operation nobody listed stays with managers."""
    if role in MANAGERS:
        return True
    if path is None or role not in ("member", "billing"):
        return False
    if not path.startswith("/api/"):
        # Page shells carry no workspace data.
        return method in ("GET", "HEAD")
    if method in ("GET", "HEAD"):
        return path in (BILLING_READS if role == "billing" else MEMBER_READS)
    grants = BILLING_WRITES if role == "billing" else MEMBER_WRITES
    return (method, path) in grants
