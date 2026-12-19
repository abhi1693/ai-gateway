"""Normalize only documented public fields. These hints never grant model access."""

import math
import re
from decimal import Decimal, InvalidOperation

from providers import definition
from providers import modalities as advertised_modes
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
    metadata_endpoint_seconds: int = Field(default=300, ge=60, le=86400)
    metadata_models_dev_seconds: int = Field(default=21600, ge=3600, le=604800)


# Exact provider keys and exact model names only. Never approximate aliases.
DEV_IDS = {"gemini": "google", "fireworks": "fireworks-ai", "together": "togetherai"}
AUTHORS = {
    "openai": "openai",
    "xai": "x-ai",
    "gemini": "google",
    "mistral": "mistralai",
    "deepseek": "deepseek",
    "typesafe": "typesafe",
}
PRICES = {"input_usd", "output_usd", "cache_read_usd", "cache_write_usd"}


def number(value, multiplier=1):
    if type(value) not in (str, int, float) or len(str(value)) > 48:
        return None
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 <= n <= 10**12 and n.as_tuple().exponent >= -30:
            return float(n * multiplier)
    except InvalidOperation:
        pass
    return None


def clean(data):
    return {
        k: v
        for k, v in data.items()
        if v is not None
        and (type(v) is bool or (type(v) in (float, int) and math.isfinite(v)))
    }


def modalities(source):
    if not isinstance(source, dict):
        return {}
    return {
        kind + "_" + mode: mode in modes
        for kind in ("input", "output")
        if (modes := advertised_modes(source, kind)) is not None
        for mode in ("text", "image", "audio", "video", "file")
    }


def native(row, provider):
    info = modalities(row)
    for key, fields in {
        "context": (
            "context_length",
            "max_context_length",
            "context_window",
            "max_model_len",
            "contextWindow",
        ),
        "output": ("max_completion_tokens", "max_output_tokens", "maxOutputTokens"),
    }.items():
        for field in fields:
            if type(row.get(field)) is int and 0 < row[field] <= 10**10:
                info[key] = row[field]
                break
    caps = row.get("capabilities")
    if isinstance(caps, dict):
        for k in ("streaming", "web_search", "structured_outputs", "reasoning"):
            if type(caps.get(k)) is bool:
                info[k] = caps[k]
    if provider == "openrouter":
        params = row.get("supported_parameters")
        if isinstance(params, list):
            info.update(
                reasoning="reasoning" in params or "reasoning_effort" in params,
                web_search="web_search_options" in params,
                structured_outputs="structured_outputs" in params,
            )
        top = row.get("top_provider")
        if isinstance(top, dict) and type(top.get("max_completion_tokens")) is int:
            info.setdefault("output", top["max_completion_tokens"])
        prices = row.get("pricing")
        if isinstance(prices, dict):
            for k, field in zip(
                ("input_usd", "output_usd", "cache_read_usd", "cache_write_usd"),
                ("prompt", "completion", "input_cache_read", "input_cache_write"),
                strict=True,
            ):
                info[k] = number(prices.get(field), 1000000)
    if provider == "typesafe":
        info["streaming"] = False
    return clean(info)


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


def developer_catalog(body):
    result = {}
    for provider, item in body.items():
        if not isinstance(item, dict):
            continue
        for key, row in item.get("models", {}).items():
            limits = row.get("limit") or {}
            cost = row.get("cost") or {}
            data = clean(
                {
                    **modalities(row.get("modalities")),
                    "context": number(limits.get("context")),
                    "output": number(limits.get("output")),
                    "input_usd": number(cost.get("input")),
                    "output_usd": number(cost.get("output")),
                    "cache_read_usd": number(cost.get("cache_read")),
                    "cache_write_usd": number(cost.get("cache_write")),
                    "structured_outputs": row.get("structured_output"),
                    "reasoning": row.get("reasoning"),
                }
            )
            if data:
                result.setdefault(provider, {})[key] = data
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
        rows[name] = clean(stats)
    return rows


def identity(raw, name):
    if name in raw["accounts"]:
        return "openai", raw["accounts"][name].get("auth", "chatgpt") == "chatgpt"
    p = raw["providers"][name]
    item = definition(p["base_url"], p.get("provider_id"))
    if p.get("oauth") == "xai":
        return "xai", True
    if (
        item.local
        or item.url.rstrip("/") != p["base_url"].rstrip("/")
        or item.id.startswith("custom-")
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
