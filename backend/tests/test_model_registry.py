"""Registry identity, private inventory, fail-safe publication and attribution."""

import json
import shutil
import time
from pathlib import Path

import httpx
import pytest
from catalog_sync import insights
from catalog_sync.model_facts import SyncSettings, identity
from config.settings import OPENAI_BASE, Provider, Settings
from conftest import own
from fastapi import FastAPI
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference.service import Router
from model_registry import api, measurements, store
from model_registry.__main__ import history, stats
from model_registry.choices import model_choices
from model_registry.resolve import bindings
from model_registry.review import preview
from model_registry.schema import Facts, Offering, offering_id, stable_id
from model_registry.sources import CatalogSettings, read_catalog, read_yaml
from observability import monitoring, rollups
from providers import BUILTINS, GROK_PROXY, definition
from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_account import SCOPE, create
from test_routing import AUTH, CHAT, DATA, seed
from test_workspace import ISSUER, IdP, app

import catalog

ROOT = Path(__file__).resolve().parents[2] / "catalog"
MODEL = "gpt-6.3-astra"
VECTOR = "text-embedding-3-small"
STANDARD = offering_id("openai", False, MODEL)
SUBSCRIPTION = offering_id("openai", True, MODEL)


def test_yaml_distinguishes_models_providers_and_access_paths():
    providers, items = read_catalog(ROOT)
    assert set(providers) == {p.id for p in BUILTINS}
    assert all(
        v.provider in providers and providers[v.provider].kind != "local" for v in items
    )
    assert {i.facts.operation for i in items} >= {
        "speech",
        "video",
        "transcription",
        "embedding",
        "audio",
        "chat",
        "decision",
        "image",
        "realtime",
        "reranking",
    }
    entries = {v.id: v for v in items}
    primary, subscription = entries[STANDARD], entries[SUBSCRIPTION]
    assert primary.id != subscription.id
    assert primary.model_id == subscription.model_id
    assert primary.facts.prices
    assert not subscription.facts.prices
    assert subscription.facts.context is None
    assert not subscription.facts.efforts
    assert "input_usd" not in store.hints(primary)  # variable tier
    assert "audio" in primary.facts.inputs
    assert "audio" not in subscription.facts.inputs
    direct = entries[offering_id("openai", False, VECTOR)]
    proxy = entries[offering_id("openrouter", False, "openai/" + VECTOR)]
    assert direct.model_id == proxy.model_id
    assert direct.id != proxy.id
    assert not proxy.facts.prices
    retiring = entries[offering_id("openai", False, "gpt-image-2")].facts.retirement
    assert retiring.shutdown == "2027-02-10"
    assert "gpt-image-2.6-flare" in retiring.replacements
    assert not entries[
        offering_id("openrouter", False, "openai/gpt-image-2")
    ].facts.retirement
    assert offering_id("gemini", False, "models/m") == offering_id("gemini", False, "m")
    gemini = next(v for v in items if v.provider == "gemini")
    prefixed = gemini.model_copy(update={"upstream_id": "models/" + gemini.upstream_id})
    assert prefixed.id == gemini.id
    assert offering_id("openai", False, "models/m") != offering_id("openai", False, "m")
    assert offering_id("openrouter", False, "a/m") != offering_id(
        "openrouter", False, "b/m"
    )
    assert offering_id("together", False, "A") != offering_id("together", False, "a")


@pytest.mark.parametrize(
    "bad",
    [
        "schema: 1\nschema: 1",
        "schema: 2",
        "schema: true",
        "schema: 1\na: &a [text]\nb: *a",
        "schema: 1\nbad: !!python/object/apply:thing []",
        "schema: 1\n---\nschema: 1",
    ],
)
def test_rejects_unsafe_or_ambiguous_yaml(tmp_path, bad):
    p = tmp_path / "a.yaml"
    p.write_text(bad)
    with pytest.raises(ValueError):
        read_yaml(p)


def test_manifest_forward_reference_and_override_precedence(tmp_path):
    shutil.copy(ROOT / "providers.yaml", tmp_path)
    models = tmp_path / "models"
    models.mkdir()
    header = """schema: 1
reviewed: "2025-01-01"
source: https://example.org/models
"""
    (models / "a.yaml").write_text(header + """provider: openrouter
defaults: {name: Default, protocols: [embeddings]}
models:
  - extends: example/vector
    omit: [family]
    description: Custom description.
""")
    (models / "b.yaml").write_text(header + """provider: openai
models:
  - model: example/vector
    name: Original
    description: Original description.
    family: Vector
    operation: embedding
    protocols: [embeddings]
    inputs: [text]
    outputs: [embedding]
    context: 8192
""")
    _, items = read_catalog(tmp_path)
    facts = {item.provider: item.facts for item in items}
    proxy = facts["openrouter"]
    assert proxy.operation == "embedding"
    assert proxy.name == "Default"
    assert proxy.description == "Custom description."
    assert proxy.family is None
    assert proxy.context is None
    assert facts["openai"].family == "Vector"


def test_manifest_validation_reports_entry_and_field_without_input(tmp_path):
    shutil.copy(ROOT / "providers.yaml", tmp_path)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "bad.yaml").write_text("""schema: 1
provider: openai
reviewed: "2025-01-01"
source: https://example.org/models
models:
  - model: example/vector
    name: Vector
    description: Vector generator.
    operation: embedding
    protocols: [embeddings]
    inputs: [text]
    outputs: [embedding]
    prices: [{direction: input, usd: sensitive-placeholder}]
""")
    with pytest.raises(ValueError, match="bad.yaml entry 1") as error:
        read_catalog(tmp_path)
    assert "prices.0.usd" in str(error.value)
    assert "sensitive-placeholder" not in str(error.value)


def test_decoded_records_are_strict():
    facts = {
        "name": "Sample",
        "description": "Typed vectors",
        "operation": "embedding",
        "protocols": ["embeddings"],
        "inputs": ["text"],
        "outputs": ["embedding"],
        "dimensions": 256,
    }
    for invalid in [
        {"outputs": ["text"]},
        {"output_limit": 512},
        {"prices": [{"direction": "input", "usd": -1}]},
        {"edits": True},
        {"mask": True},
        {"inputs": ["text", "text"]},
        {"context": "12"},
        {"token": "x"},
        {"prices": [{"direction": "input", "usd": 1}] * 2},
        {"released": "2026-02-30"},
        {"retirement": {"shutdown": "2026-02-30", "source": "https://example.org"}},
        {"retirement": {"shutdown": "2027-01-01", "source": "file:///private"}},
    ]:
        with pytest.raises(ValueError):
            Facts.model_validate(facts | invalid)
    for url in (
        "file:///example",
        "http://test.example",
        "javascript:alert(1)",
        "https://name:secret@example.org",
        "https://example.org\n",
    ):
        with pytest.raises(ValueError):
            Offering(
                provider="openai",
                channel="api",
                upstream_id="a",
                canonical_id="creator/a",
                reviewed="2026-01-01",
                source=url,
                facts=Facts(**facts),
            )


async def test_republish_last_known_good_and_pin(storage, tmp_path):
    folder = tmp_path / "catalog"
    shutil.copytree(ROOT, folder)
    cfg = CatalogSettings(catalog_directory=folder)
    now = int(time.time())
    old = (await history(storage))[0]["id"]
    unchanged = await preview(storage, store.prepare(folder))
    assert unchanged["candidate"] == unchanged["active"] == old
    for key in ("providers", "models", "listings"):
        assert not any(unchanged[key].values())
    assert not await store.synchronize(storage, now, settings=cfg, force=True)
    file = folder / "models/openai.yaml"
    initial = file.read_text()
    file.write_text(initial + "\nunknown: true\n")
    await store.synchronize(storage, now + 1, settings=cfg, force=False)
    assert not (await history(storage))[0]["failed"]  # not due
    await store.synchronize(storage, now + 310, settings=cfg)
    info = await history(storage)
    assert info[0]["failed"]
    assert info[0]["id"] == old
    file.write_text(
        initial.replace("name: GPT-6.3 Astra", "name: Revised display name")
    )
    changes = await preview(storage, store.prepare(folder))
    assert changes["models"]["changed"] == {"openai/" + MODEL: ["name"]}
    assert not changes["requires_allow_removals"]
    assert (await history(storage))[0]["id"] == old
    new = await store.synchronize(storage, now + 311, settings=cfg, force=True)
    assert new
    assert new != old
    await store.pin(storage, old)
    assert not await store.synchronize(storage, now + 700, settings=cfg, force=True)
    assert next(r for r in await history(storage) if r["active"])["id"] == old
    with pytest.raises(ValueError):
        await store.pin(storage, "not-retained")
    await store.pin(storage, None)
    assert await store.synchronize(storage, now + 701, settings=cfg) == new
    async with storage.connect() as conn:
        assert (
            await conn.execute(
                text(
                    "SELECT count(DISTINCT model_id),count(*) FROM catalogoffering WHERE id=:key"
                ),
                {"key": STANDARD},
            )
        ).one() == (1, 2)
    # Equal-sized replacements must not bypass the removal check.
    originals = {p: p.read_text() for p in (folder / "models").glob("openrouter*.yaml")}
    for gateway, original in originals.items():
        gateway.write_text(original.replace("upstream_id: ", "upstream_id: renamed-"))
    replacement = await preview(storage, store.prepare(folder))
    assert replacement["requires_allow_removals"]
    assert len(replacement["listings"]["added"]) == len(
        replacement["listings"]["removed"]
    )
    with pytest.raises(ValueError, match="removal"):
        await store.synchronize(storage, now + 702, settings=cfg, force=True)
    for path in (folder / "models").glob("*.yaml"):
        if path.name != "openai.yaml":
            path.unlink()
    with pytest.raises(ValueError, match="removal"):
        await store.synchronize(storage, now + 702, settings=cfg, force=True)
    assert await store.synchronize(
        storage, now + 703, settings=cfg, force=True, allow_removals=True
    )
    file.write_text(initial)
    assert await store.synchronize(
        storage, now + 704, settings=cfg, force=True, allow_removals=True
    )
    assert len(await history(storage)) == 3


def test_authenticated_catalog_is_workspace_independent(storage):
    idp = IdP()
    with app(storage, idp) as client:
        assert client.get("/api/account/catalog").status_code == 401
        assert client.get("/api/workspace/catalog").status_code == 401
        assert client.get("/o/" + "b" * 32 + "/providers/openai").status_code == 303
        assert idp.login(client, "catalog-viewer", register=True).status_code == 303
        owner = client.headers.pop(SCOPE)
        response = client.get("/api/account/catalog")
        assert response.headers["cache-control"] == "no-store"
        document = api.ModelRegistry.model_validate(response.json())
        assert document.models
        assert document.providers
        assert all(m.creator == m.canonical_id.split("/")[0] for m in document.models)
        image = next(
            m for m in document.models if m.canonical_id == "openai/gpt-image-2"
        )
        assert image.creator == "openai"
        assert image.family == "GPT Image"
        assert any(o.provider == "openrouter" for o in image.offerings)
        offers = {o.id: o for m in document.models for o in m.offerings}
        assert {path.method for path in offers[STANDARD].media} == {
            "openai_hosted",
            "openai_responses_image",
        }
        assert [path.method for path in offers[SUBSCRIPTION].media] == ["codex"]
        vector = offers[offering_id("openai", False, VECTOR)]
        assert vector.implemented
        assert not vector.media
        assert "provider.test" not in response.text
        assert '"base_url"' not in response.text
        assert "credentials" not in response.text
        assert "accounts" not in response.json()
        assert owner not in response.text
        assert client.get("/api/workspace/catalog").status_code == 400
        other = create(client)["id"]
        for wid in (owner, other):
            client.headers[SCOPE] = wid
            view = client.get("/api/workspace/catalog")
            assert view.status_code == 200
            assert view.json() == {
                "revision": document.revision,
                "accounts": {},
                "activity": {},
                "local_models": [],
            }
            assert view.headers["cache-control"] == "no-store"
            assert client.get("/api/account/catalog").content == response.content
        client.headers[SCOPE] = "a" * 32
        for path in ("/api/workspace/catalog", "/api/account/catalog"):
            assert client.get(path).status_code == 404


async def test_local_catalog_follows_owned_workspaces_and_current_rules(storage):
    model = "lab/qwen3:4b-q4_K_M"
    path = "/api/account/catalog/local"
    idp = IdP()
    with app(storage, idp) as c:
        assert c.get(path).status_code == 401
        idp.login(c, "other-owner", register=True)
        other = c.headers[SCOPE]
        idp.login(c, "local-owner", register=True)
        first = c.headers[SCOPE]
        second = create(c)["id"]
        public = c.get("/api/account/catalog").content
        assert c.get(path).json() == []
        async with AsyncSession(storage) as session, session.begin():
            for owner, ids in [
                (first, ["ollama", "vllm"]),
                (second, ["lmstudio"]),
                (other, ["ollama"]),
            ]:
                row = await session.get(db.Workspace, owner)
                row.config = {
                    **row.config,
                    "providers": {
                        provider: {
                            "provider_id": provider,
                            "base_url": "https://private-endpoint.test/v1",
                        }
                        for provider in ids
                    },
                }
                if owner == first:
                    row.rules = {"vllm": {model: False}}
                for name in [*ids, "removed"]:
                    session.add(
                        db.InventorySnapshot(
                            owner=owner,
                            name=name,
                            checked=123,
                            data={
                                "models": {
                                    (
                                        model if owner != other else "foreign-model"
                                    ): "listed",
                                    "invisible": "hidden",
                                },
                                "facts": {
                                    model: {"context": 4096, "private": "secret"}
                                },
                            },
                        )
                    )
        async with AsyncSession(storage) as session:
            who = (await session.get(db.Workspace, first)).identity
            account = await model_choices(session, who, None)
            scoped = await model_choices(session, who, first)
            assert account["ollama"] == account["lmstudio"] == [model]
            assert scoped["ollama"] == scoped["vllm"] == [model]
            assert "lmstudio" not in scoped
        response = c.get(path)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        models = response.json()
        assert len(models) == 3
        assert {(m["workspace_id"], m["provider"], m["enabled"]) for m in models} == {
            (first, "ollama", True),
            (first, "vllm", False),
            (second, "lmstudio", True),
        }
        assert all(m["model"] == model and m["context"] == 4096 for m in models)
        assert all(m["inputs"] is None and m["reasoning"] is None for m in models)
        assert "private-endpoint" not in response.text
        assert "secret" not in response.text
        assert model.encode() not in public
        assert c.get("/api/account/catalog").content == public
        for owner in (first, second):
            workspace = c.get("/api/workspace/catalog", headers={SCOPE: owner}).json()
            assert not workspace["accounts"]
            assert not workspace["activity"]
            assert workspace["local_models"] == [
                m for m in models if m["workspace_id"] == owner
            ]
        assert (
            c.get("/api/workspace/catalog", headers={SCOPE: other}).status_code == 404
        )
        idp.login(c, "other-owner")
        assert [m["model"] for m in c.get(path).json()] == ["foreign-model"]


def provider(url=OPENAI_BASE):
    return {"base_url": url, "provider_id": "openai"}


async def test_rename_is_stable_and_recreation_is_new(storage):
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.identity = "owner"
        row.registered_at = 1
        row.config = Settings(
            providers={"before": provider()},
            projects={"app": {"providers": ["before"]}},
        ).model_dump()
        await s.flush()
        await s.refresh(row)
        revision = row.revision
        before = row.connection_ids["before"]
    await db.update_connection(
        storage,
        {"owner": "local", "identity": "owner"},
        "before",
        "after",
        revision,
        False,
    )
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        assert row.connection_ids == {"after": before}
        assert (await bindings(s, row))["after"].connection_id == before
        raw = row.config
        row.config = {"accounts": {}, "providers": {}, "projects": {}}
        await s.flush()
        await s.refresh(row)
        assert row.connection_ids == {}
        row.config = raw
        await s.flush()
        await s.refresh(row)
        assert row.connection_ids["after"] != before


async def test_workspace_inventory_never_promotes_private_or_spoofed_ids(storage):
    async with AsyncSession(storage) as s, s.begin():
        who = db.identity(ISSUER, "first")
        row = await own(s, db.new_workspace(who), who)
        row.config = Settings(
            accounts={"plus": {}},
            providers={
                "official": provider(),
                "proxy": provider("https://host.example/v1"),
            },
            projects={"app": {"providers": ["official", "proxy", "codex"]}},
        ).model_dump()
        row.rules = {"official": {MODEL: False}}
        first = row.id
        s.add(row)
        who = db.identity(ISSUER, "second")
        other = await own(s, db.new_workspace(who), who)
        second = other.id
        s.add(other)
        await s.flush()
        for name in ("official", "proxy", "plus"):
            s.add(
                db.InventorySnapshot(
                    owner=first,
                    name=name,
                    checked=42,
                    data={
                        "models": {
                            MODEL: "listed",
                            VECTOR: "listed",
                            "private-model": "listed",
                        },
                        "defaults": [],
                        "facts": {MODEL: {}, VECTOR: {}, "private-model": {}},
                    },
                )
            )
    with_view = api.WorkspaceCatalog.model_validate_json(
        await api.overlay(storage, first)
    )
    vector_id = offering_id("openai", False, VECTOR)
    assert set(with_view.accounts) == {STANDARD, SUBSCRIPTION, vector_id}
    assert [row.name for row in with_view.accounts[vector_id]] == ["official"]
    assert with_view.accounts[STANDARD][0].name == "official"
    assert not with_view.accounts[STANDARD][0].enabled
    assert with_view.accounts[SUBSCRIPTION][0].name == "plus"
    assert with_view.accounts[SUBSCRIPTION][0].enabled
    assert not api.WorkspaceCatalog.model_validate_json(
        await api.overlay(storage, second)
    ).accounts
    async with AsyncSession(storage) as s:
        owner = await s.get(db.Workspace, first)
    entries = await insights.enrich(
        storage,
        owner,
        [{"source": "provider/official", "error": "offline"}],
        {},
        SyncSettings(metadata_public_sync=False),
    )
    assert entries[0]["insights"][MODEL]["model_id"] == stable_id(
        "release", "openai/" + MODEL
    )
    assert entries[0]["insights"][MODEL]["sources"]["context"] == "Registry"
    assert VECTOR in entries[0]["models"]
    assert "private-model" in entries[0]["models"]
    for url, expected in [
        ("https://proxy.example/v1", (None, False)),
        (GROK_PROXY, ("xai", True)),
    ]:
        assert (
            identity(
                {
                    "accounts": {},
                    "providers": {
                        "x": {"oauth": "xai", "base_url": url, "provider_id": "xai"}
                    },
                },
                "x",
            )
            == expected
        )


async def test_serving_and_activity_link_only_real_permitted_calls(storage):
    await seed(storage, Policy())
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.config = Settings(
            providers={"primary": provider()},
            projects={"app": {"providers": ["primary"]}},
        ).model_dump()
        row.rules = {"primary": {"gpt-6.2-sol": False}}
        await s.flush()
        await s.refresh(row)
        connection = row.connection_ids["primary"]
    posts = []

    def send(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": k}
                        for k in (MODEL, VECTOR, "gpt-6.2-sol", "private-model")
                    ]
                },
            )
        posts.append(json.loads(request.content)["model"])
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"total_tokens": 9},
            },
        )

    server = FastAPI()
    server.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    prefix = "primary/"
    with TestClient(server) as c:
        ids = {m["id"] for m in c.get("/v1/models", headers=AUTH).json()["data"]}
        assert ids == {prefix + MODEL, prefix + "private-model"}
        for forbidden in (VECTOR, "gpt-6.2-sol", "gpt-6.1-terra"):
            result = c.post(
                CHAT, headers=AUTH, json=DATA | {"model": prefix + forbidden}
            )
            assert result.status_code == 404, result.text
        for target in (MODEL, "private-model"):
            result = c.post(
                CHAT,
                headers=AUTH | {"X-AI-Trace": "true"},
                json=DATA | {"model": prefix + target},
            )
            assert result.status_code == 200, result.text
            if target == MODEL:
                trace = result.headers["x-ai-trace-id"]
        assert posts == [MODEL, "private-model"]
        assert "offering_id" not in c.get("/v1/traces", headers=AUTH).text
    details = await monitoring.details(storage, "local", trace)
    call = details.calls[0]
    assert call.provider_id == "openai"
    assert call.offering_id == STANDARD
    assert call.model_id == stable_id("release", "openai/" + MODEL)
    assert call.operation == "chat"
    assert call.catalog_revision
    now = int(time.time())
    bucket = now // 3600 * 3600 - 7200
    async with AsyncSession(storage) as s, s.begin():
        item = await s.get(db.RequestLog, trace)
        assert item.monitor["calls"][0]["connection_id"] == connection
        item.created = bucket + 1
        # Include an identically bound evaluation call, which must never count as live.
        s.add(
            db.RequestLog(
                trace_id="a" * 32,
                owner=item.owner,
                token_id=item.token_id,
                scope=item.scope,
                requested=item.requested,
                created=bucket + 2,
                monitor=item.monitor,
                delivery=item.delivery,
                data=item.data | {"benchmark": True},
            )
        )
    await rollups.refresh(storage, now)
    with_view = api.WorkspaceCatalog.model_validate_json(
        await api.overlay(storage, "local")
    )
    observed = with_view.activity[STANDARD][0]
    assert observed.calls == observed.successes == 1
    assert observed.through == bucket + 3600
    await rollups.refresh(storage, now)
    totals = await stats(storage, 7)
    assert len(totals) == 1
    assert totals[0]["calls"] == 1
    assert totals[0]["offering"] == STANDARD
    for private in ("primary", "local", trace, connection, "private-model"):
        assert private not in json.dumps(totals)
    async with AsyncSession(storage) as s, s.begin():
        await s.delete(await s.get(db.RequestLog, trace))
    await rollups.refresh(storage, now)
    assert not await stats(storage, 7)


async def test_workspace_counts_are_scoped_and_aggregates_reconcile(storage):
    now = int(time.time())
    bucket = now // 3600 * 3600 - 3600
    async with AsyncSession(storage) as s, s.begin():
        who = db.identity(ISSUER, "other")
        other = await own(s, db.new_workspace(who), who)
        s.add(other)
        await s.flush()
        for owner, elapsed in (("local", 120), (other.id, 1100)):
            calls = measurements.Calls()
            attempt = {
                "dispatched": True,
                "success": owner == "local",
                "latency_ms": elapsed + 40,
                "dispatch_ms": 40,
            }
            link = {
                "role": "answer",
                "index": 0,
                "provider_id": "openai",
                "model_id": stable_id("release", "openai/" + MODEL),
                "offering_id": STANDARD,
                "operation": "chat",
                "connection": "not-shared",
            }
            calls.add(
                {"attempts": [attempt, dict(attempt, dispatched=False), attempt]},
                {"calls": [link, dict(link, index=1)]},
            )
            s.add(
                db.MonitorHour(
                    owner=owner,
                    bucket=bucket,
                    data={"live": {"offerings": calls.dump()}},
                )
            )
    await measurements.consolidate(storage, now, 0, 10)
    totals = await stats(storage, 1)
    assert len(totals) == 1
    by_provider = await stats(storage, 1, "provider")
    assert by_provider[0]["provider"] == "openai"
    assert "offering" not in by_provider[0]
    by_model = await stats(storage, 1, "model")
    assert by_model[0]["model"] == "openai/" + MODEL
    assert "provider" not in by_model[0]
    assert by_model[0]["calls"] == by_provider[0]["calls"] == 2
    assert (
        totals[0]["calls"],
        totals[0]["successes"],
        totals[0]["average_ms"],
        totals[0]["p95_upper_ms"],
    ) == (2, 1, 610, 2000)
    async with AsyncSession(storage) as s, s.begin():
        activity = await measurements.workspace_activity(s, "local", now)
        assert len(activity) == 1
        assert activity[STANDARD][0].calls == 1
        assert activity[STANDARD][0].average_ms == 120
        await s.delete(await s.get(db.MonitorHour, ("local", bucket)))
    await measurements.consolidate(storage, now, 0, 10)
    assert (await stats(storage, 1))[0]["average_ms"] == 1100
    await measurements.consolidate(storage, now, bucket + 1, 10)
    assert not await stats(storage, 1)


async def test_reassigned_listing_keeps_previous_model_measurements_separate(storage):
    now = int(time.time())
    bucket = now // 3600 * 3600 - 3600
    old_id = stable_id("release", "openai/previous-release")
    calls = measurements.Calls()
    calls.add(
        {"attempts": [{"dispatched": True, "latency_ms": 180, "success": True}]},
        {
            "calls": [
                {
                    "role": "answer",
                    "index": 0,
                    "operation": "chat",
                    "provider_id": "openai",
                    "offering_id": STANDARD,
                    "model_id": old_id,
                }
            ]
        },
    )
    async with AsyncSession(storage) as s, s.begin():
        s.add(
            db.MonitorHour(
                owner="local", bucket=bucket, data={"live": {"offerings": calls.dump()}}
            )
        )
    await measurements.consolidate(storage, now, 0, 10)
    historical = await stats(storage, 1, "model")
    assert len(historical) == 1
    assert historical[0]["model"] == old_id
    async with AsyncSession(storage) as s:
        assert not await measurements.workspace_activity(s, "local", now)


async def test_workspace_media_is_per_connection_and_per_rule(storage):
    service = definition(OPENAI_BASE)
    enabled = provider() | {"video_generation": True}
    info = {"output_video": True, "structured_outputs": True, "reasoning": True}
    catalog.image_facts(
        info, service.capabilities({"id": MODEL}, provider=Provider(**enabled))
    )
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.config = Settings(
            providers={"one": provider(), "two": enabled, "three": provider()},
            features={
                "one": {
                    "models": {
                        MODEL: {"image_editing": False, "structured_output": False}
                    }
                },
                "two": {"defaults": {"image_generation": False}},
                "three": {"models": {MODEL: {"image_references": False}}},
            },
            projects={"app": {"providers": ["one", "two", "three"]}},
        ).model_dump()
        for name in ("one", "two", "three"):
            s.add(
                db.InventorySnapshot(
                    owner="local",
                    name=name,
                    checked=100,
                    data={
                        "models": {MODEL: "listed"},
                        "defaults": [],
                        "facts": {MODEL: info},
                    },
                )
            )
    data = api.WorkspaceCatalog.model_validate_json(await api.overlay(storage, "local"))
    accounts = {a.name: a for a in data.accounts[STANDARD]}
    assert accounts["one"].operations == ["chat", "image"]
    assert not accounts["one"].structured
    assert not accounts["one"].image.image_mask
    assert accounts["one"].inputs == ["text", "image"]
    assert accounts["two"].operations == ["chat", "video"]
    assert not accounts["two"].image
    assert accounts["three"].image.image_mask
    assert accounts["three"].image.image_max_inputs == 1
    assert not accounts["three"].image.image_references
    assert "video" not in accounts["three"].operations

    async with AsyncSession(storage) as s, s.begin():
        inventory = await s.get(db.InventorySnapshot, {"owner": "local", "name": "two"})
        inventory.data = inventory.data | {"models": {MODEL: "hidden"}}
    updated = api.WorkspaceCatalog.model_validate_json(
        await api.overlay(storage, "local")
    )
    assert {a.name for a in updated.accounts[STANDARD]} == {"one", "three"}


@pytest.mark.parametrize(
    ("provider_id", "url", "oauth", "expected"),
    [
        (None, OPENAI_BASE + "/", None, ("openai", False, "openai", False)),
        ("openai", "https://proxy.example/v1", None, (None, False, "custom", False)),
        ("custom", OPENAI_BASE, None, (None, False, "custom", False)),
        ("ollama", "http://private:11434/v1", None, (None, False, "ollama", True)),
        (None, GROK_PROXY, "xai", ("xai", True, "xai", False)),
        ("openai", GROK_PROXY, "xai", (None, False, "custom", False)),
    ],
)
async def test_binding_trust_and_billing_service(
    storage, provider_id, url, oauth, expected
):
    from types import SimpleNamespace

    config = {
        "accounts": {},
        "providers": {
            "x": {"provider_id": provider_id, "base_url": url, "oauth": oauth}
        },
    }
    row = SimpleNamespace(config=config, connection_ids={"x": "stable"})
    async with AsyncSession(storage) as session:
        binding = (await bindings(session, row))["x"]
    assert binding.connection_id == "stable"
    assert binding.provider == expected[0]
    assert binding.subscription == expected[1]
    assert binding.service == expected[2]
    assert binding.local == expected[3]
    assert identity(config, "x") == expected[:2]
