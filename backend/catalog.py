#!/opt/codex/.venv/bin/python
"""List provider models without starting turns or following provider links."""

import argparse
import asyncio
import json
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping
from contextvars import Context
from pathlib import Path
from ssl import SSLContext
from typing import TYPE_CHECKING, NotRequired, TypedDict

import httpx
from concurrency.async_work import TLS, compute, decode, file_io
from config.settings import DEFAULT_CATALOG_MINUTES
from identity.provider_oauth import credential
from models.codex import CodexModel
from providers import reasoning_levels
from providers.base import image_facts, model_id
from providers.endpoints import provider_transport
from providers.registry import catalog_adapter
from providers.transport import ERRORS, CatalogError, collect_pages
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database

if TYPE_CHECKING:
    from config.settings import Provider, Settings
    from httpx import AsyncBaseTransport
    from inference.pool import Account as WorkerAccount
    from model_registry.resolve import Binding
    from providers import Capabilities
    from providers.transport import FactMap, Page, Payload
    from sqlalchemy.ext.asyncio import AsyncEngine

type Headers = dict[str, str] | Callable[[], Awaitable[dict[str, str]]]
type Credentials = tuple[Headers, SSLContext]
type Listing = dict[str, str]


class InventoryItem(TypedDict):
    source: str
    models: NotRequired[Listing]
    defaults: NotRequired[list[str]]
    error: NotRequired[str]


WORKERS = Path("/run/codex/workers.json")


def worker_url(index: int) -> str:
    return f"ws://127.0.0.1:{4600 + index}"


def connection(
    provider: "Provider",
    key: "str | Callable[[], Awaitable[dict[str, str]]] | None" = None,
) -> Credentials:
    headers = {"Accept-Encoding": "identity"}
    if key is not None and not provider.base_url.startswith("https://"):
        raise ValueError("Provider credentials require HTTPS")
    if callable(key):
        return key, TLS
    if key is not None:
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("Invalid provider secret")
        headers["Authorization"] = "Bearer " + key
    return headers, TLS


def _codex_page(result: "Payload", facts: "FactMap | None") -> "Page":
    rows = result["data"]
    if not isinstance(rows, list):
        raise TypeError
    models = {}
    for row in rows:
        name = model_id(row.get("model", row.get("id")))
        status = "listed"
        if row.get("hidden"):
            status = "hidden"
        elif row.get("isDefault") is True:
            status = "default"
        models[name] = status
        if facts is not None:
            from catalog_sync.model_facts import native

            info = native(row, "codex")
            info.setdefault("input_text", True)
            image_facts(info, CodexModel(name).inventory_capabilities(info))
            levels = reasoning_levels(row)
            if levels is not None:
                info["reasoning"] = bool(levels)
                info["reasoning_efforts"] = list(levels)
            facts[name] = info
    return models, result.get("nextCursor")


async def codex_models(
    account: "WorkerAccount", facts: "FactMap | None" = None
) -> Listing:
    async def fetch(cursor: str | None) -> "Page":
        result = await account.rpc(
            "model/list", {"includeHidden": True, "cursor": cursor}
        )
        return await compute(_codex_page, result, facts)

    async with asyncio.timeout(12):
        return await collect_pages(fetch)


async def resolve_headers(headers: Headers) -> dict[str, str]:
    if callable(headers):
        return await headers()
    return headers


async def http_models(
    provider: "Provider",
    transport: "AsyncBaseTransport | None" = None,
    credentials: Credentials | None = None,
    capabilities: "dict[str, Capabilities] | None" = None,
    facts: "FactMap | None" = None,
    *,
    purpose: str = "chat",
) -> Listing:
    item = catalog_adapter(provider)
    headers, tls = credentials or connection(provider)
    async with (
        asyncio.timeout(15),
        httpx.AsyncClient(
            verify=tls,
            trust_env=False,
            headers=await resolve_headers(headers),
            transport=provider_transport(provider, tls, transport),
            follow_redirects=False,
        ) as client,
    ):
        if purpose == "rerank":
            return await item.list_rerank(client, provider)
        if purpose == "translation":
            return await item.list_translations(client, provider)
        if purpose == "transcription":
            return await item.list_transcriptions(client, provider)
        if purpose == "speech":
            return await item.list_speech(
                client, provider, capabilities if capabilities is not None else {}
            )
        if purpose == "embedding":
            return await item.list_embeddings(client, provider)
        return await item.list_models(
            client, provider, capabilities=capabilities, facts=facts
        )


def is_visible(models: Mapping[str, object], name: str) -> bool:
    return models.get(name, "hidden") != "hidden"


def visible_names(models: Mapping[str, object]) -> Iterator[str]:
    """Disabled models remain visible to workspace administrators."""
    return (name for name in models if is_visible(models, name))


class Cache:
    """Share refreshes and allow bounded reuse only for known direct models."""

    MISS_SECONDS = 60
    GRACE_SECONDS = 30
    RETRY_SECONDS = 5

    def __init__(self, minutes: int = DEFAULT_CATALOG_MINUTES) -> None:
        self.minutes = minutes
        self.miss_after: float = 0
        self.lock = asyncio.Lock()
        self.until: float = 0
        self.models: set[str] | None = None
        self.pending: asyncio.Task[set[str] | None] | None = None

    async def get(
        self,
        lookup: "Callable[[], Awaitable[Mapping[str, object]]]",
        *,
        model: str | None = None,
        members: set[str] | None = None,
    ) -> set[str] | None:
        now = asyncio.get_running_loop().time()
        known = (
            model is not None
            and self.models is not None
            and model in (self.models if members is None else members)
        )
        if now < self.until:
            if (
                model is not None
                and not known
                and self.models is not None
                and now >= self.miss_after
            ):
                return await self._refresh(lookup, miss=True)
            return self.models
        if known and now < self.until + self.GRACE_SECONDS:
            if self.pending is None and not self.lock.locked():
                # A refresh outlives the request. Do not inherit its trace or credentials.
                self.pending = asyncio.create_task(
                    self._refresh(lookup), context=Context()
                )
                self.pending.add_done_callback(self._finished, context=Context())
            return self.models
        return await self._refresh(lookup)

    def _finished(self, task: asyncio.Task[set[str] | None]) -> None:
        self.pending = None
        if not task.cancelled() and task.exception() is not None:
            task.get_loop().call_exception_handler(
                {
                    "message": "Background model catalog refresh failed",
                    "exception": task.exception(),
                }
            )

    async def _refresh(
        self,
        lookup: "Callable[[], Awaitable[Mapping[str, object]]]",
        *,
        miss: bool = False,
    ) -> set[str] | None:
        async with self.lock:
            loop = asyncio.get_running_loop()
            now = loop.time()
            if now < self.until and not (miss and now >= self.miss_after):
                return self.models
            try:
                models = await lookup()
                self.models = set(visible_names(models))
            except ERRORS:
                # An unfamiliar model must not evict a still-valid listing.
                if loop.time() >= self.until:
                    self.models = None
                    self.until = loop.time() + self.RETRY_SECONDS
                self.miss_after = loop.time() + self.MISS_SECONDS
                return None
            self.miss_after = loop.time() + self.MISS_SECONDS
            self.until = loop.time() + self.minutes * 60
            return self.models


class OperationCatalog:
    """Partition listings once per refresh. Fetch dedicated catalogs only on demand."""

    def __init__(
        self,
        provider: "Provider",
        transport: "AsyncBaseTransport | None",
        credentials: Credentials,
        capabilities: "dict[str, Capabilities]",
        binding: "Binding | None",
        minutes: int,
    ) -> None:
        self.provider = provider
        self.transport = transport
        self.credentials = credentials
        self.capabilities = capabilities
        self.binding = binding
        self.adapter = catalog_adapter(provider)
        self.chat = Cache(minutes)
        self.rerankers: set[str] = set()
        self.rerank_catalog = (
            Cache(minutes) if self.adapter.dedicated_rerank(provider) else None
        )
        self.moderators: set[str] = set()
        self.translations: set[str] = set()
        self.translation_catalog = (
            Cache(minutes) if self.adapter.dedicated_translations(provider) else None
        )
        self.transcriptions: set[str] = set()
        self.transcription_catalog = (
            Cache(minutes) if self.adapter.dedicated_transcriptions(provider) else None
        )
        self.speech_ids: set[str] = set()
        self.speech_catalog = (
            Cache(minutes) if self.adapter.dedicated_speech(provider) else None
        )
        self.speech_caps: dict[str, Capabilities] = {}
        self.vectors: set[str] = set()
        self.embedding_catalog = (
            Cache(minutes) if self.adapter.dedicated_embeddings(provider) else None
        )

    def _vector_ids(self, models: Listing) -> set[str]:
        ids = {
            m for m, caps in self.capabilities.items() if caps.protocol == "embeddings"
        }
        if self.binding and self.binding.index:
            for name in visible_names(models):
                contract = self.binding.resolve(name)
                if contract and contract.operation == "embedding":
                    ids.add(name)
        return ids

    async def refresh(self) -> Listing:
        models = await http_models(
            self.provider, self.transport, self.credentials, self.capabilities
        )
        ids = self._vector_ids(models)
        self.dual = {m for m, caps in self.capabilities.items() if caps.embeddings}
        self.vectors = ids | self.dual
        self.rerankers = {
            name
            for name, caps in self.capabilities.items()
            if caps.rerank and is_visible(models, name)
        }
        self.moderators = {
            name
            for name, caps in self.capabilities.items()
            if caps.moderation and is_visible(models, name)
        }
        self.translations = {
            name
            for name, caps in self.capabilities.items()
            if caps.translation and is_visible(models, name)
        }
        self.transcriptions = {
            name
            for name, caps in self.capabilities.items()
            if caps.transcription and is_visible(models, name)
        }
        self.speech_ids = set()
        for name, caps in self.capabilities.items():
            if caps.protocol in ("speech", "transcription", "moderation", "rerank"):
                ids.add(name)
            if (caps.protocol == "speech" or caps.speech) and is_visible(models, name):
                self.speech_ids.add(name)
        return (
            {m: state for m, state in models.items() if m not in ids} if ids else models
        )

    async def _speech_models(self) -> Listing:
        return await http_models(
            self.provider,
            self.transport,
            self.credentials,
            self.speech_caps,
            purpose="speech",
        )

    def _dedicated(
        self, purpose: str
    ) -> tuple[Cache, Callable[[], Awaitable[Listing]]] | None:
        if purpose == "rerank" and self.rerank_catalog:
            return self.rerank_catalog, self._rerank_models
        if purpose == "translation" and self.translation_catalog:
            return self.translation_catalog, self._translation_models
        if purpose == "transcription" and self.transcription_catalog:
            return self.transcription_catalog, self._transcription_models
        if purpose == "speech" and self.speech_catalog:
            return self.speech_catalog, self._speech_models
        if purpose == "embedding" and self.embedding_catalog:
            return self.embedding_catalog, self._embedding_models
        return None

    async def get(
        self, *, purpose: str = "chat", model: str | None = None
    ) -> set[str] | None:
        if dedicated := self._dedicated(purpose):
            cache, lookup = dedicated
            return await cache.get(lookup, model=model)
        group = {
            "speech": "speech_ids",
            "moderation": "moderators",
            "rerank": "rerankers",
            "transcription": "transcriptions",
            "translation": "translations",
            "embedding": "vectors",
        }.get(purpose)
        chat = await self.chat.get(
            self.refresh, model=model, members=getattr(self, group) if group else None
        )
        if chat is None:
            return None
        if group:
            members: set[str] = getattr(self, group)
            return members
        return self._chat_models(chat)

    def _chat_models(self, chat: set[str]) -> set[str]:
        # A dedicated single-purpose vLLM schema can be the only operation hint.
        if self.adapter.local:
            for catalog, explicit in (
                (self.rerank_catalog, self.rerankers),
                (self.transcription_catalog, self.transcriptions),
                (self.translation_catalog, self.translations),
            ):
                if catalog and catalog.models:
                    chat = chat - (catalog.models - explicit)
        if (
            self.embedding_catalog
            and self.adapter.separate_vector_ids
            and self.embedding_catalog.models
        ):
            return chat - (self.embedding_catalog.models - self.dual)
        return chat

    async def _rerank_models(self) -> Listing:
        return await http_models(
            self.provider, self.transport, self.credentials, purpose="rerank"
        )

    async def _translation_models(self) -> Listing:
        return await http_models(
            self.provider, self.transport, self.credentials, purpose="translation"
        )

    async def _transcription_models(self) -> Listing:
        return await http_models(
            self.provider, self.transport, self.credentials, purpose="transcription"
        )

    async def _embedding_models(self) -> Listing:
        return await http_models(
            self.provider, self.transport, self.credentials, purpose="embedding"
        )


def _describe(
    source: str, models: Listing, binding: "Binding | None", disabled: Collection[str]
) -> InventoryItem:
    defaults = []
    statuses = {}
    for model, status in models.items():
        if binding and not binding.compatible(model):
            continue
        if status == "default":
            defaults.append(model)
        if status != "hidden" and model in disabled:
            status = "disabled"
        statuses[model] = status
    return {"source": source, "models": statuses, "defaults": defaults}


async def _check(
    source: str,
    lookup: Awaitable[Listing],
    binding: "Binding | None",
    disabled: Collection[str],
) -> InventoryItem:
    try:
        return await compute(_describe, source, await lookup, binding, disabled)
    except CatalogError as exc:
        return {"source": source, "error": str(exc)}
    except ERRORS:
        return {"source": source, "error": "catalog unavailable"}


def _connections(
    providers: Mapping[str, "Provider"],
    engine: "AsyncEngine | None",
    row: database.Workspace,
) -> dict[str, Credentials]:
    return {
        name: connection(p, credential(engine, row, name))
        for name, p in providers.items()
    }


async def inventory(
    cfg: "Settings",
    row: database.Workspace | None = None,
    accounts: Iterable["WorkerAccount"] = (),
    engine: "AsyncEngine | None" = None,
    facts: "dict[str, FactMap] | None" = None,
    *,
    names: Collection[str] | None = None,
) -> list[InventoryItem]:
    # Scope before resolving credentials or contacting any upstream.
    providers = {
        name: p for name, p in cfg.providers.items() if names is None or name in names
    }
    subscriptions = set(cfg.accounts)
    if names is not None:
        subscriptions.intersection_update(names)
    keys = await compute(_connections, providers, engine, row) if row else {}
    registered: dict[str, Binding] = {}
    if row and engine is not None:
        from model_registry.resolve import bindings

        async with AsyncSession(engine) as session:
            registered = await bindings(session, row)

    def check(
        kind: str, name: str, lookup: Awaitable[Listing]
    ) -> Awaitable[InventoryItem]:
        disabled = frozenset(row.disabled.get(name, ())) if row else ()
        return _check(f"{kind}/{name}", lookup, registered.get(name), disabled)

    def details(name: str) -> "FactMap | None":
        return facts.setdefault(name, {}) if facts is not None else None

    jobs = []
    for name, provider in providers.items():
        lookup = (
            http_models(provider, credentials=keys[name], facts=details(name))
            if row
            else http_models(provider)
        )
        jobs.append(check("provider", name, lookup))
    missing = subscriptions.copy()
    for account in accounts:
        name = account.name
        if name in subscriptions:
            missing.discard(name)
            jobs.append(check("codex", name, codex_models(account, details(name))))
    results = await asyncio.gather(*jobs)
    results.extend(
        {"source": "codex/" + name, "error": "worker unavailable"}
        for name in sorted(missing)
    )
    return results


async def main() -> int:
    from inference.pool import Account

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if a catalog is unavailable or has no visible models",
    )
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    engine = database.engine()
    try:
        return await listing(engine, args, parser, Account)
    finally:
        await engine.dispose()


async def listing(
    engine: "AsyncEngine",
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    account_type: "type[WorkerAccount]",
) -> int:
    async with AsyncSession(engine) as session:
        row = await session.get(database.Workspace, args.workspace)
        if not row or not row.identity or row.registered_at is None:
            parser.error("Unknown workspace")
    try:
        registry = await decode(await file_io(WORKERS.read_bytes))
    except FileNotFoundError:
        registry = {}
    accounts = [
        account_type(name, url) for name, url in registry.get(row.id, {}).items()
    ]
    results = await inventory(database.configuration(row), row, accounts, engine)
    print(json.dumps(results, indent=2))
    return int(
        args.check
        and any(
            not any(
                status not in ("hidden", "disabled")
                for status in r.get("models", {}).values()
            )
            for r in results
        )
    )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
