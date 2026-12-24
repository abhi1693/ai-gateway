"""OpenAPI responses for browser routes that return a detail message."""

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    detail: str


def error_response(description: str) -> dict[str, object]:
    return {"model": ErrorDetail, "description": description}
