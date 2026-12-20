#!/opt/codex/.venv/bin/python
"""List provider models without starting turns or following provider links."""

import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path

import database
import httpx
import openrouter_images
import openrouter_video
from async_work import TLS, compute, decode, file_io
from endpoints import provider_transport
from provider_oauth import credential
from providers import Capabilities, definition, reasoning_levels
from settings import FEATURE_DEFAULTS
from websockets.exceptions import WebSocketException

ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    OSError,
    httpx.HTTPError,
    WebSocketException,
)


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


async def bounded(response):
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > 8 * 1024**2:
            raise ValueError
        yield chunk


def model_id(value):
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or value.startswith("/")
        or not 1 <= len(value) <= 256
    ):
        raise ValueError
    return value


async def pages(fetch, codex):
    def index(rows):
        batch = {}
        for row in rows:
            name = model_id(row.get("model", row.get("id")) if codex else row["id"])
            status = "listed"
            if codex and row.get("hidden"):
                status = "hidden"
            elif codex and row.get("isDefault") is True:
                status = "default"
            batch[name] = status
        return batch

    models = {}
    cursor = None
    seen = set()
    for _ in range(100):
        page = await fetch(cursor)
        rows = page["data"]
        if not isinstance(rows, list):
            raise TypeError
        models.update(await compute(index, rows))
        if codex:
            cursor = page.get("nextCursor")
        elif page.get("has_more"):
            cursor = page.get("last_id") or rows[-1]["id"] if rows else None
            if not cursor:
                raise ValueError
        else:
            cursor = None
        if not cursor:
            return models
        if not isinstance(cursor, str) or cursor in seen:
            raise ValueError
        seen.add(cursor)
    raise ValueError


def image_facts(info, caps):
    path = caps.image or caps
    if "image" not in (path.outputs or ()):
        return
    info["output_image"] = True
    info["input_text"] = "text" in (path.inputs or ("text",))
    info["output_text"] = "text" in (caps.outputs or ())
    info["input_image"] = path.image_inputs
    info["image_profile"] = path.image_profile(
        FEATURE_DEFAULTS.model_dump()
    ).model_dump()


async def codex_models(account, facts=None):
    async def fetch(cursor):
        result = await account.rpc(
            "model/list", {"includeHidden": True, "cursor": cursor}
        )
        if facts is not None:
            from model_facts import native

            for row in result["data"]:
                name = model_id(row.get("model", row.get("id")))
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
        return result

    async with asyncio.timeout(12):
        return await pages(fetch, True)


async def resolve_headers(headers):
    if callable(headers):
        return await headers()
    return headers


class CatalogError(ValueError):
    """Only locally defined messages may reach the workspace."""


async def check_access(response, provider):
    if (
        response.status_code not in (400, 401, 403)
        or definition(provider.base_url, provider.provider_id).id != "gemini"
    ):
        response.raise_for_status()
        return
    # Never forward upstream messages or metadata, which may contain identifiers.
    body = await decode(b"".join([part async for part in bounded(response)]))
    reasons = {
        item.get("reason")
        for item in body.get("error", {}).get("details", [])
        if isinstance(item, dict)
    }
    if "API_KEY_SERVICE_BLOCKED" in reasons:
        raise CatalogError(
            "Google blocked model listing for this key (API_KEY_SERVICE_BLOCKED). Check that the key allows the Generative Language API, or replace it in Providers with a Gemini API key from Google AI Studio."
        )
    if "SERVICE_DISABLED" in reasons:
        raise CatalogError(
            "Enable the Generative Language API in the Google Cloud project for this connection, then refresh."
        )
    if "API_KEY_INVALID" in reasons:
        raise CatalogError(
            "Google rejected this API key. Update the Gemini connection in Providers."
        )
    response.raise_for_status()


async def google_limits(client, provider, models, facts):
    # The compatibility catalog owns availability. Only enrich its exact resource
    # names on Google's own host, never a user-supplied compatible destination.
    params = {"pageSize": 1000}
    auth = client.headers.get("authorization", "")
    async with asyncio.timeout(5):
        for _ in range(10):
            request = client.build_request(
                "GET",
                provider.base_url.rstrip("/").removesuffix("/openai") + "/models",
                params=params,
            )
            if not provider.oauth and auth.startswith("Bearer "):
                del request.headers["authorization"]
                request.headers["x-goog-api-key"] = auth[7:]
            response = await client.send(request, stream=True)
            try:
                response.raise_for_status()
                body = await decode(b"".join([c async for c in bounded(response)]))
            finally:
                await response.aclose()
            for row in body["models"]:
                name = model_id(row["name"])
                if name in models:
                    for key, field in (
                        ("input", "inputTokenLimit"),
                        ("output", "outputTokenLimit"),
                    ):
                        value = row.get(field)
                        if type(value) is int and 0 < value <= 10**10:
                            facts.setdefault(name, {})[key] = value
            token = body.get("nextPageToken")
            if not isinstance(token, str) or not token or len(token) > 2048:
                return
            params["pageToken"] = token


async def http_models(
    provider, transport=None, credentials=None, capabilities=None, facts=None
):
    discovered = {}
    item = definition(provider.base_url, provider.provider_id)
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

        async def fetch(cursor):
            async with client.stream(
                "GET",
                provider.base_url.rstrip("/") + item.models_path,
                params={"after": cursor} if cursor else {},
            ) as response:
                await check_access(response, provider)
                data = await decode(
                    b"".join([part async for part in bounded(response)])
                )
            return await compute(parse_page, data)

        def parse_page(data):
            if item.id == "typesafe":
                rows = data["models"]
                if not isinstance(rows, list):
                    raise TypeError
                if facts is not None:
                    facts.update(
                        {model_id(row["name"]): {"streaming": False} for row in rows}
                    )
                return {"data": [{"id": row["name"]} for row in rows]}
            if item.id in ("together", "fireworks") and isinstance(data, list):
                data = {"data": data}
            if provider.oauth == "xai":
                rows = (
                    data
                    if isinstance(data, list)
                    else data.get("models", data.get("data"))
                )
                supported = []
                for row in rows:
                    backend = (
                        row.get("api_backend")
                        or row.get("apiBackend")
                        or row.get("backend")
                        or "chat"
                    ).lower()
                    if backend not in {"chat", "language", "responses"}:
                        continue
                    name = model_id(row.get("id") or row.get("model"))
                    levels = reasoning_levels(row)
                    caps = item.capabilities(row)
                    if backend == "responses":
                        caps = Capabilities(
                            protocol="responses",
                            efforts=levels,
                            inputs=tuple(
                                m
                                for m in ("text", "image")
                                if caps.inputs is None or m in caps.inputs
                            ),
                            outputs=("text",),
                        )
                    if caps != Capabilities():
                        discovered[name] = caps
                    if facts is not None and (
                        levels is not None or "image" in (caps.outputs or ())
                    ):
                        info = facts.setdefault(name, {})
                        image_facts(info, caps)
                        if levels is not None:
                            info["reasoning_efforts"] = list(levels)
                    supported.append({"id": name})
                data = {
                    **(data if isinstance(data, dict) else {}),
                    "data": supported,
                }
            else:
                rows = data["data"]
                if not isinstance(rows, list):
                    raise TypeError
                if rows and data.get("has_more") and not data.get("last_id"):
                    data["last_id"] = rows[-1]["id"]
                data["data"] = []
                for row in rows:
                    if item.supports_chat(row):
                        name = model_id(row["id"])
                        data["data"].append({"id": name})
                        if facts is not None:
                            from model_facts import native

                            facts[name] = native(row, item.id)
                            if (levels := reasoning_levels(row)) is not None:
                                facts[name]["reasoning_efforts"] = list(levels)
                        if (
                            capabilities is not None
                            or facts is not None
                            or provider.openai_api
                        ):
                            discovered[name] = item.capabilities(row, provider=provider)
                            if facts is not None:
                                image_facts(facts[name], discovered[name])
                            if facts is not None and discovered[name].video:
                                facts[name]["output_video"] = True
            return data

        models = await pages(fetch, False)
        if provider.openrouter_api:
            # The chat API omits image-only models. Never infer a new endpoint
            # from a model ID, a third-party base URL or provider metadata.
            try:
                async with (
                    asyncio.timeout(4),
                    client.stream(
                        "GET", openrouter_images.IMAGES + "/models"
                    ) as response,
                ):
                    await check_access(response, provider)
                    rows = await decode(
                        b"".join([part async for part in bounded(response)])
                    )
                names = await compute(
                    lambda: [
                        (model_id(row["id"]), caps)
                        for row in rows["data"]
                        if isinstance(row, dict)
                        and (caps := openrouter_images.capability(row))
                    ]
                )
            except ERRORS:
                names = []
            for name, caps in names:
                if name in models:
                    chat = discovered.get(name, Capabilities())
                    # Preserve the model's existing text path under the same ID.
                    outputs = tuple(x for x in (chat.outputs or ()) if x != "image")
                    caps = replace(chat, outputs=outputs or ("text",), image=caps)
                else:
                    models[name] = "listed"
                discovered[name] = caps
                if facts is not None:
                    info = facts.setdefault(name, {})
                    if caps.image_only:
                        info.update(
                            streaming=False,
                            structured_outputs=False,
                            web_search=False,
                            reasoning=False,
                        )
                    image_facts(info, caps)
        if (
            provider.video_generation
            and item.id == "openrouter"
            and provider.video_available
        ):
            # A dedicated catalog failure must not break regular chat or expand grants.
            try:
                async with (
                    asyncio.timeout(4),
                    client.stream(
                        "GET", openrouter_video.VIDEOS + "/models"
                    ) as response,
                ):
                    await check_access(response, provider)
                    rows = await decode(
                        b"".join([part async for part in bounded(response)])
                    )
                names = await compute(
                    lambda: [
                        (model_id(row["id"]), openrouter_video.controls(row))
                        for row in openrouter_video.eligible(rows["data"])
                    ]
                )
            except ERRORS:
                names = []
            for name, controls in names:
                if name in models:
                    continue
                models[name] = "listed"
                discovered[name] = Capabilities(
                    protocol="video",
                    **controls,
                    inputs=("text",),
                    outputs=("video",),
                    streaming=False,
                    web_search=False,
                    structured=False,
                    efforts=(),
                    usage=False,
                )
                if facts is not None:
                    facts[name] = {
                        "input_text": True,
                        "output_text": False,
                        "output_video": True,
                        "streaming": False,
                        "structured_outputs": False,
                        "web_search": False,
                        "reasoning": False,
                    }
        if (
            facts is not None
            and item.id == "gemini"
            and provider.base_url.rstrip("/") == item.url
        ):
            try:
                await google_limits(client, provider, models, facts)
            except ERRORS:
                # Some keys are restricted to the compatibility endpoint.
                pass
        if capabilities is not None:
            capabilities.clear()
            capabilities.update(discovered)
        return models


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
