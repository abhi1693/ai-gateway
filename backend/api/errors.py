"""OpenAPI responses for browser routes that return a detail message."""

from collections.abc import Callable
from typing import Any

from fastapi import HTTPException
from fastapi.routing import APIRoute
from pydantic import BaseModel


class ErrorDetail(BaseModel):
    detail: str


class OrganizationRequired(HTTPException):
    """Let the browser distinguish a missing membership from a permission denial."""

    header = "X-Organization-Required"

    def __init__(self) -> None:
        super().__init__(
            403,
            "Create an organization or accept an invitation to continue.",
            headers={self.header: "true"},
        )


def error_response(description: str) -> dict[str, object]:
    return {"model": ErrorDetail, "description": description}


class BrowserRoute(APIRoute):
    """Declare shared browser errors before FastAPI builds response fields."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        responses = dict(kwargs.pop("responses", None) or {})
        if kwargs.get("include_in_schema", True):
            if path.startswith("/api/") or path == "/auth/logout":
                responses.setdefault(
                    400, error_response("Invalid host or scope selection.")
                )
                responses.setdefault(401, error_response("Sign in required."))
                responses.setdefault(
                    403, error_response("Insufficient access or invalid CSRF token.")
                )
                responses.setdefault(
                    503, error_response("Service temporarily unavailable.")
                )
            if (
                path.startswith(("/api/workspace", "/api/account/"))
                or path == "/api/account"
            ):
                responses.setdefault(
                    404, error_response("Account or workspace not found.")
                )
            responses.setdefault(422, error_response("Invalid input."))
        super().__init__(path, endpoint, responses=responses, **kwargs)
