"""Project one trusted API listing without changing access or adapter support."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from config.settings import Strict
from model_registry.schema import Codes, Identifier, Operation, Price
from pydantic import Field

from .model_facts import SyncSettings

SOURCE = "AI Model Catalog"
INDEX = "_index"


class CatalogDetails(Strict):
    checked: int | None = None
    status: Literal["active", "preview", "listed", "deprecated", "retired", "missing"]
    canonical_id: Identifier | None = None
    capabilities: Codes
    parameters: Codes
    reasoning_efforts: Codes
    replacements: list[Identifier] = Field(max_length=32)
    retirement: str | None = None


class PublicPrices(Strict):
    source: str
    expires: int
    rates: list[Price]
    operation: Operation | None = None


@dataclass(frozen=True, slots=True)
class Reference:
    checked: int
    expires: int
    facts: dict[str, float | bool]
    details: dict[str, Any]
    blocks: list[dict[str, Any]]
    price_checked: int
    price_expires: int


def lookup(
    data: Mapping[str, Any], key: str | None, now: float, settings: SyncSettings
) -> Reference | None:
    if not settings.metadata_public_sync or not key or not (item := data.get(key)):
        return None
    index = data.get(INDEX, {})
    if (
        not settings.model_catalog_url
        or index.get("origin") != settings.model_catalog_url
    ):
        return None
    ttl = settings.metadata_price_seconds
    checks = index["sources"]
    checked = checks.get(item["source"], 0)
    if not checked or checked + ttl <= now:
        return None
    details = dict(item["details"], checked=checked)
    facts = item["facts"]
    expires = checked + ttl
    if metadata := item.get("metadata_source"):
        extra = checks.get(metadata, 0) + ttl
        if now >= extra:
            facts = {}
            details = dict(
                details, capabilities=[], parameters=[], reasoning_efforts=[]
            )
        else:
            expires = min(expires, extra)
    if notice := item.get("notice_source"):
        until = checks.get(notice, 0) + ttl
        if now >= until:
            details = dict(details, retirement=None, replacements=[])
        else:
            expires = min(expires, until)
    # A correction is independently reviewed. An ordinary rate must have a
    # successful price check, which can precede the model listing check.
    if review := item.get("review"):
        price_checked = checked
        price_expires = min(checked + ttl, review["expires"])
        if now < review["reviewed"]:
            price_expires = 0
    else:
        price_checked = min(checked, checks.get(item.get("price_source"), 0))
        price_expires = price_checked + ttl
    for source in item.get("rate_sources", ()):
        price_checked = min(price_checked, checks.get(source, 0))
        price_expires = min(price_expires, price_checked + ttl)
    if "valid_until" in item:
        price_expires = min(price_expires, item["valid_until"])
    if retirement := item.get("shutdown"):
        price_expires = min(price_expires, retirement)
        if now >= retirement and details.get("retirement"):
            details["status"] = "retired"
        elif retirement > now:
            expires = min(expires, retirement)
    return Reference(
        checked,
        expires,
        facts,
        details,
        item["blocks"] if now < price_expires else [],
        price_checked,
        price_expires,
    )
