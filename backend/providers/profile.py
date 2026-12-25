"""Reviewed provider information shared by listings and connection choices."""

from ipaddress import ip_address
from typing import Annotated, Literal
from urllib.parse import urlsplit

from config.settings import Strict
from pydantic import Field, field_validator

Description = Annotated[str, Field(min_length=1, max_length=1500)]


def _numeric_label(label: str) -> bool:
    if label.isdecimal():
        return True
    return (
        label[:2].lower() == "0x"
        and bool(label[2:])
        and all(char in "0123456789abcdefABCDEF" for char in label[2:])
    )


def _require_public_hostname(hostname: str) -> None:
    try:
        address = ip_address(hostname)
    except ValueError:
        if (
            all(_numeric_label(label) for label in hostname.rstrip(".").split("."))
            or "." not in hostname
            or hostname.endswith((".localhost", ".internal", ".local", ".lan"))
        ):
            raise ValueError("Expected a public hostname") from None
    else:
        if not address.is_global:
            raise ValueError("Expected a public address")


class Profile(Strict):
    kind: Literal["direct", "host", "gateway", "local"]
    description: Description
    docs: str
    homepage: str
    status: str | None = None

    @field_validator("docs", "homepage", "status")
    @classmethod
    def public_link(cls, value: str | None) -> str | None:
        if value is not None:
            url = urlsplit(value)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.password is not None
                or "\\" in value
                or any(c.isspace() for c in value)
                or not value.isprintable()
            ):
                raise ValueError("Invalid public link")
            _require_public_hostname(url.hostname)
            if url.port not in (None, 443):
                raise ValueError("Unexpected source port")
        return value
