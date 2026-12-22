#!/opt/codex/.venv/bin/python
"""List provider models without starting turns or following provider links."""

import argparse
import asyncio
import json
from pathlib import Path

import database
import httpx
from async_work import TLS, compute, decode, file_io
from endpoints import provider_transport
from provider_oauth import credential
from providers import Capabilities, reasoning_levels
from providers.base import image_facts, model_id
from providers.registry import catalog_adapter
from providers.transport import ERRORS, CatalogError, collect_pages

WORKERS = Path("/run/codex/workers.json")


def worker_url(index):
    return f"ws://127.0.0.1:{4600 + index}"


def connection(provider, key=None):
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


def _codex_page(result, facts):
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
            from model_facts import native

            info = native(row, "codex")
            info.setdefault("input_text", True)
            image_facts(
                info,
                Capabilities(
                    inputs=("text", "image")
                    if info.get("input_image", True)
                    else ("text",),
                    outputs=("text", "image"),
                ),
            )
            levels = reasoning_levels(row)
            if levels is not None:
                info["reasoning"] = bool(levels)
                info["reasoning_efforts"] = list(levels)
            facts[name] = info
    return models, result.get("nextCursor")


async def codex_models(account, facts=None):
    async def fetch(cursor):
        result = await account.rpc(
            "model/list", {"includeHidden": True, "cursor": cursor}
        )
        return await compute(_codex_page, result, facts)

    async with asyncio.timeout(12):
        return await collect_pages(fetch)


async def resolve_headers(headers):
    if callable(headers):
        return await headers()
    return headers


async def http_models(
    provider, transport=None, credentials=None, capabilities=None, facts=None
):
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
        return await item.list_models(
            client, provider, capabilities=capabilities, facts=facts
        )


class Cache:
    """Coalesce concurrent catalog reads and retry failed lookups quickly."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.until = 0
        self.models = None

    async def get(self, lookup, *args):
        async with self.lock:
            loop = asyncio.get_running_loop()
            if loop.time() >= self.until:
                try:
                    models = await lookup(*args)
                    self.models = {
                        name for name, status in models.items() if status != "hidden"
                    }
                except ERRORS:
                    self.models = None
                self.until = loop.time() + (60 if self.models is not None else 5)
            return self.models


async def inventory(cfg, row=None, accounts=(), engine=None, facts=None, *, names=None):
    # Scope before resolving credentials or contacting any upstream.
    providers = {
        name: p for name, p in cfg.providers.items() if names is None or name in names
    }
    subscriptions = (
        cfg.accounts.keys() if names is None else cfg.accounts.keys() & names
    )

    def details(name):
        return facts.setdefault(name, {}) if facts is not None else None

    def describe(name, models):
        if binding := registered.get(name.split("/", 1)[1]):
            models = {
                m: status for m, status in models.items() if binding.compatible(m)
            }
        defaults = [model for model, status in models.items() if status == "default"]
        if row:
            blocked = row.disabled.get(name.split("/", 1)[1], [])
            for model in blocked:
                if model in models:
                    models[model] = "disabled"
        return {"source": name, "models": models, "defaults": defaults}

    async def check(name, lookup):
        try:
            return await compute(describe, name, await lookup)
        except CatalogError as exc:
            return {"source": name, "error": str(exc)}
        except ERRORS:
            return {"source": name, "error": "catalog unavailable"}

    def connections():
        return {
            name: connection(p, credential(engine, row, name))
            for name, p in providers.items()
        }

    keys = await compute(connections) if row else {}
    registered = {}
    if row and engine is not None:
        from model_registry.resolve import bindings

        async with database.AsyncSession(engine) as session:
            registered = await bindings(session, row)
    jobs = [
        check(
            "provider/" + name,
            http_models(
                p,
                credentials=keys[name],
                facts=details(name),
            )
            if row
            else http_models(p),
        )
        for name, p in providers.items()
    ]
    for account in accounts:
        if account.name in subscriptions:
            jobs.append(
                check(
                    "codex/" + account.name,
                    codex_models(account, details(account.name)),
                )
            )
    results = list(await asyncio.gather(*jobs))
    for name in subscriptions - {account.name for account in accounts}:
        results.append({"source": "codex/" + name, "error": "worker unavailable"})
    return results


async def main():
    from pool import Account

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


async def listing(engine, args, parser, Account):
    async with database.AsyncSession(engine) as session:
        row = await session.get(database.Workspace, args.workspace)
        if not row or not row.identity or row.registered_at is None:
            parser.error("Unknown workspace")
    try:
        registry = await decode(await file_io(WORKERS.read_bytes))
    except FileNotFoundError:
        registry = {}
    accounts = [Account(name, url) for name, url in registry.get(row.id, {}).items()]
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
