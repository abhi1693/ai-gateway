"""Normalize only documented public fields. These hints never grant model access."""

import re

from providers import BUILTINS, GROK_PROXY, definition
from providers.facts import clean, common_facts, number
from providers.registry import builtin
from pydantic import Field
from settings import Environment

# Grok Build's stable channel is a plain version string. Accept no other
# header content, even from a previously stored public feed.
GROK_FEED = "grok-client"
GROK_STABLE = "https://x.ai/cli/stable"
GROK_BASELINE = "1.0.116"
VERSION = r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}"


def grok_version(value):
    if not isinstance(value, str) or not re.fullmatch(VERSION, value):
        raise ValueError("Invalid Grok release")
    return {"version": value}


class SyncSettings(Environment):
    grok_client_version: str = Field(default="", pattern=rf"^({VERSION})?$")
    metadata_public_sync: bool = True
    metadata_catalog_seconds: int = Field(default=900, ge=300, le=86400)
    metadata_price_seconds: int = Field(default=21600, ge=900, le=86400)
    metadata_endpoint_seconds: int = Field(default=300, ge=60, le=86400)


# Exact provider keys and exact model names only. Never approximate aliases.
AUTHORS = {
    "openai": "openai",
    "xai": "x-ai",
    "gemini": "google",
    "mistral": "mistralai",
    "deepseek": "deepseek",
    "typesafe": "typesafe",
}
PRICES = {"input_usd", "output_usd", "cache_read_usd", "cache_write_usd", "request_usd"}


def native(row, provider):
    item = builtin(provider)
    return item.model_facts(row) if item else common_facts(row)


def public_catalog(body):
    result = {}
    for row in body["data"]:
        key = row["id"]
        if not isinstance(key, str) or not 0 < len(key) <= 256 or not key.isprintable():
            continue
        facts = native(row, "openrouter")
        scores = (row.get("benchmarks") or {}).get("artificial_analysis") or {}
        for name in ("intelligence_index", "decision_index", "coding_agent_index"):
            if (value := number(scores.get(name))) is not None:
                facts[name] = value
        if facts:
            result[key] = facts
    return result


def endpoints(body):
    rows = {}
    for item in body["data"]["endpoints"]:
        name = item.get("name")
        if not isinstance(name, str) or len(name) > 256 or not name.isprintable():
            continue
        stats = native(item, "openrouter")
        for period in ("5m", "30m", "1d"):
            stats["uptime_" + period] = number(item.get("uptime_last_" + period))
        for field in ("latency", "throughput"):
            values = item.get(field + "_last_30m") or {}
            for percentile in ("p50", "p75", "p90", "p99"):
                stats[field + "_" + percentile] = number(values.get(percentile))
        # Several service tiers can share a display name.
        tag = item.get("tag")
        if name in rows:
            suffix = (
                tag
                if isinstance(tag, str) and tag.isprintable() and len(tag) <= 128
                else "variant"
            )
            key = f"{name} · {suffix}"
            i = 2
            while key in rows:
                key = f"{name} · {suffix} ({i})"
                i += 1
            name = key
        rows[name] = clean(stats)
    return rows


def identity(raw, name):
    if name in raw["accounts"]:
        return "openai", raw["accounts"][name].get("auth", "chatgpt") == "chatgpt"
    p = raw["providers"][name]
    item = definition(p["base_url"], p.get("provider_id"))
    if p.get("oauth") == "xai":
        return (
            ("xai", True)
            if p.get("provider_id") in (None, "xai")
            and p["base_url"].rstrip("/") == GROK_PROXY
            else (None, False)
        )
    if (
        item.local
        or item.url.rstrip("/") != p["base_url"].rstrip("/")
        or item not in BUILTINS
    ):
        return None, False
    return item.id, False


def reference_id(provider, model):
    # Google returns resource names. Only metadata lookups use the bare ID.
    return model.removeprefix("models/") if provider == "gemini" else model


def public_id(provider, model):
    model = reference_id(provider, model)
    if provider == "openrouter":
        return model
    if provider in AUTHORS:
        return AUTHORS[provider] + "/" + model
    return None
