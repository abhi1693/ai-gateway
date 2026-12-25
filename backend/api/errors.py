"""OpenAPI responses for browser routes that return a detail message."""

from collections.abc import Callable
from typing import Any

from fastapi.routing import APIRoute
from pydantic import BaseModel


class ErrorDetail(BaseModel):
    detail: str


def error_response(description: str) -> dict[str, object]:
    return {"model": ErrorDetail, "description": description}


class BrowserRoute(APIRoute):
    """Declare shared browser errors before FastAPI builds response fields."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        responses = dict(kwargs.pop("responses", None) or {})
        if kwargs.get("include_in_schema", True):
            if path.startswith(("/api/", "/auth/accounts")) or path == "/auth/logout":
                responses.setdefault(401, error_response("Sign in required."))
            responses.setdefault(422, error_response("Invalid input."))
        super().__init__(path, endpoint, responses=responses, **kwargs)
