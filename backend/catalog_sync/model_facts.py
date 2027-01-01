"""Normalize only documented public fields. These hints never grant model access."""

import re
from collections.abc import Mapping
from typing import Any

from config.settings import Environment
from models.facts import common_facts
from providers.registry import builtin, connection_target
from pydantic import Field, HttpUrl, field_validator

# Grok Build's stable channel is a plain version string. Accept no other
# header content, even from a previously stored public feed.
GROK_FEED = "grok-client"
GROK_STABLE = "https://x.ai/cli/stable"
GROK_BASELINE = "1.0.116"
VERSION = r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}"


def grok_version(value: object) -> dict[str, str]:
    if not isinstance(value, str) or not re.fullmatch(VERSION, value):
        raise ValueError("Invalid Grok release")
    return {"version": value}


class SyncSettings(Environment):
    grok_client_version: str = Field(default="", pattern=rf"^({VERSION})?$")
    metadata_public_sync: bool = True
    model_catalog_url: str = "https://models-api.wardnai.dev"
    metadata_catalog_seconds: int = Field(default=900, ge=300, le=86400)
    metadata_price_seconds: int = Field(default=21600, ge=900, le=86400)

    @field_validator("model_catalog_url")
    @classmethod
    def catalog_origin(cls, value: str) -> str:
        if not value:
            return ""
        url = HttpUrl(value)
        if (
            url.scheme != "https"
            or url.username is not None
            or url.password is not None
            or url.path != "/"
            or url.query is not None
            or url.fragment is not None
        ):
            raise ValueError("Expected an HTTPS catalog origin without credentials")
        return str(url).rstrip("/")


PRICES = {"input_usd", "output_usd", "cache_read_usd", "cache_write_usd", "request_usd"}


def native(row: dict[str, Any], provider: str) -> dict[str, object]:
    item = builtin(provider)
    return item.model_facts(row) if item else common_facts(row)


def identity(raw: Mapping[str, Any], name: str) -> tuple[str | None, bool]:
    target = connection_target(raw, name)
    return target.provider, target.subscription


def reference_id(provider: str, model: str) -> str:
    # Google returns resource names. Only metadata lookups use the bare ID.
    return model.removeprefix("models/") if provider == "gemini" else model
