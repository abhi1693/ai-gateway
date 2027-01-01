"""Validate the AI Model Catalog index and changed provider shards before publication."""

import asyncio
import re
from contextlib import aclosing
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any

import httpx
from concurrency.async_work import compute
from model_registry.schema import Identifier
from price_feeds.rates import HOSTED, price_id
from price_feeds.wardn import price_blocks
from protocols.router_json import loads, unique_object
from pydantic import BaseModel, TypeAdapter

from .public_models import INDEX, CatalogDetails

MAX_INDEX = 2 * 1024**2
MAX_SHARDS = 32 * 1024**2
MODEL_ID = TypeAdapter(Identifier)


class _Review(BaseModel):
    reviewed: str
    expires: str


class _Listing(BaseModel):
    source: str
    metadata_source: str | None = None
    price_source: str | None = None
    notice_source: str | None = None
    price_review: _Review | None = None
    inputs: list[str] = []
    outputs: list[str] = []
    capabilities: dict[str, bool] = {}
    parameters: dict[str, bool] = {}


def _midnight(day: str) -> int:
    parsed = date.fromisoformat(day)
    if day != parsed.isoformat():
        raise ValueError("Invalid catalog date")
    return int(datetime(parsed.year, parsed.month, parsed.day, tzinfo=UTC).timestamp())


def _supported(flags: dict[str, bool]) -> list[str]:
    return sorted(key for key, value in flags.items() if value is True)


def _listing(row: dict[str, Any]) -> dict[str, Any]:
    listing = _Listing.model_validate(row, strict=True)
    details = CatalogDetails(
        status=row["status"],
        canonical_id=row.get("canonical_id"),
        capabilities=_supported(listing.capabilities),
        parameters=_supported(listing.parameters),
        reasoning_efforts=row.get("reasoning_efforts", []),
        retirement=row.get("retirement"),
        replacements=row.get("replacements", []),
    )
    facts: dict[str, int | bool] = {}
    for key, field in (
        ("context", "context"),
        ("input", "input_limit"),
        ("output", "output_limit"),
    ):
        limit = row.get(field)
        if type(limit) is int and 0 < limit <= 10**10:
            facts[key] = limit
    for flag in ("streaming", "web_search", "structured_outputs", "reasoning"):
        value = listing.capabilities.get(flag)
        if type(value) is bool:
            facts[flag] = value
    for side, modes in (("input", listing.inputs), ("output", listing.outputs)):
        for mode in modes:
            if mode in ("text", "image", "audio", "video", "pdf", "file"):
                facts[side + "_" + ("file" if mode == "pdf" else mode)] = True
    result: dict[str, Any] = {
        "source": listing.source,
        "metadata_source": listing.metadata_source,
        "price_source": listing.price_source,
        "notice_source": listing.notice_source,
        "details": details.model_dump(exclude_none=True),
        "facts": facts,
        "blocks": price_blocks(row),
    }
    if row.get("valid_until") is not None:
        try:
            deadline = datetime.fromisoformat(row["valid_until"])
            if deadline.tzinfo is None:
                raise ValueError("Naive price deadline")
            result["valid_until"] = int(deadline.timestamp())
        except (ValueError, TypeError, OverflowError):
            result["blocks"] = []
    if details.retirement:
        result["shutdown"] = _midnight(details.retirement)
    if result["blocks"]:
        tariff = row.get("tariff") or row.get("details") or {}
        rates = tariff.get("rates", [])
        sources = {r["source"] for r in rates if "source" in r}
        if rates and listing.metadata_source and not row.get("tariff"):
            sources.add(listing.metadata_source)
        if sources:
            result["rate_sources"] = sorted(sources)
    if review := listing.price_review:
        result["review"] = {
            "reviewed": _midnight(review.reviewed),
            "expires": _midnight(review.expires),
        }
    return result


def _document(raw: bytearray) -> dict[str, Any]:
    body = loads(raw, object_pairs_hook=unique_object, parse_float=Decimal)
    if (
        not isinstance(body, dict)
        or type(body["schema_version"]) is not int
        or body["schema_version"] != 1
    ):
        raise ValueError("Unsupported catalog schema")
    return body


def _shard(raw: bytearray, provider: str, entry: dict[str, Any]) -> dict[str, Any]:
    if len(raw) != entry["bytes"] or sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError("Catalog revision changed")
    body = _document(raw)
    rows = body["models"]
    if (
        body["provider"]["id"] != provider
        or not isinstance(rows, list)
        or len(rows) != entry["model_count"]
    ):
        raise ValueError("Unexpected catalog provider")
    entries: dict[str, Any] = {}
    for row in rows:
        model = MODEL_ID.validate_python(row["upstream_id"], strict=True)
        key = price_id(provider, model)
        if (
            not key
            or key in entries
            or row["provider"] != provider
            or row["access"] != "api"
        ):
            raise ValueError("Unexpected catalog listing")
        entries[key] = _listing(row)
    return entries


def _checks(rows: list[dict[str, Any]], now: int) -> dict[str, int]:
    checks = {}
    for row in rows:
        url = row["url"]
        if not isinstance(url, str) or not url or url in checks:
            raise ValueError("Invalid source identity")
        checked = 0
        if type(row["stale"]) is not bool:
            raise ValueError("Invalid catalog source state")
        if not row["stale"]:
            if not row.get("checked_at"):
                raise ValueError("Missing source check time")
            stamp = datetime.fromisoformat(row["checked_at"])
            if stamp.tzinfo is None or stamp.timestamp() > now + 300:
                raise ValueError("Invalid source check time")
            checked = min(now, int(stamp.timestamp()))
        checks[url] = checked
    if not checks:
        raise ValueError("No catalog sources")
    return checks


def _providers(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    entries = {}
    size = 0
    for provider in sorted(HOSTED.intersection(body["providers"])):
        item = body["providers"][provider]
        if (
            item["id"] != provider
            or item["path"] != f"/v1/shards/{provider}.json"
            or not re.fullmatch("[a-f0-9]{64}", item["sha256"])
            or type(item["model_count"]) is not int
            or not 0 < item["model_count"] <= 10_000
            or type(item["bytes"]) is not int
            or item["bytes"] <= 0
        ):
            raise ValueError("Invalid provider manifest")
        size += item["bytes"]
        entries[provider] = {k: item[k] for k in ("bytes", "sha256", "model_count")}
    if not entries or size > MAX_SHARDS:
        raise ValueError("Empty or oversized catalog")
    return entries


async def _read(
    client: httpx.AsyncClient, url: str, limit: int, etag: str | None = None
) -> tuple[bytearray, str | None]:
    # Keep the connection pool, but never inherit session headers or cookies.
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip"}
    if etag:
        headers["If-None-Match"] = etag
    request = httpx.Request("GET", url, headers=headers)
    async with aclosing(
        await client.send(request, stream=True, auth=None, follow_redirects=False)
    ) as response:
        if response.status_code == 304 and etag:
            return bytearray(), etag
        response.raise_for_status()
        content = bytearray()
        async for chunk in response.aiter_bytes():
            if len(content) + len(chunk) > limit:
                raise ValueError("Oversized catalog download")
            content.extend(chunk)
        if not content:
            raise ValueError("Empty catalog download")
        tag = response.headers.get("ETag", "")
        return content, tag if re.fullmatch(r'(?:W/)?"[!#-~]{1,128}"', tag) else None


async def has_changes(client: httpx.AsyncClient, origin: str, checked: int) -> bool:
    """A compact hint only. Never install prices from an event or page past a gap."""
    params = httpx.QueryParams(
        since=datetime.fromtimestamp(checked, UTC).isoformat(), compact=True, limit=20
    )
    async with asyncio.timeout(12):
        raw, _ = await _read(client, f"{origin}/v1/changes?{params}", MAX_INDEX)
    page = await compute(loads, raw, object_pairs_hook=unique_object)
    return bool(page["has_more"]) or any(
        row["provider"] in HOSTED for row in page["items"]
    )


async def refresh(
    client: httpx.AsyncClient,
    origin: str,
    previous: dict[str, Any],
    now: int,
) -> dict[str, Any]:
    cached = previous.get(INDEX, {})
    if cached.get("origin") != origin:
        cached = {}
    async with asyncio.timeout(30):
        raw, tag = await _read(
            client, origin + "/v1/index.json", MAX_INDEX, cached.get("etag")
        )
        if not raw:
            return previous
        index = await compute(_document, raw)
        checks = _checks(index["sources"], now)
        providers = _providers(index)
        result: dict[str, Any] = {}
        for provider, entry in providers.items():
            if cached.get("providers", {}).get(provider) == entry:
                rows = {
                    k: v for k, v in previous.items() if k.startswith(provider + "/")
                }
            else:
                url = f"{origin}/v1/shards/{provider}.json"
                payload, _ = await _read(client, url, entry["bytes"])
                rows = await compute(_shard, payload, provider, entry)
            if len(rows) != entry["model_count"]:
                raise ValueError("Incomplete catalog revision")
            result.update(rows)
    result[INDEX] = {
        "origin": origin,
        "etag": tag,
        "providers": providers,
        "sources": checks,
        "next_change": min(
            (
                item["valid_until"]
                for item in result.values()
                if item.get("valid_until", 0) > now and item["blocks"]
            ),
            default=None,
        ),
    }
    return result
