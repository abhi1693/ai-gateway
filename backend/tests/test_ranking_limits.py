"""Enforce live capacity, catalog limits and policy inheritance at ranking time."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from inference import routing
from model_registry.resolve import Binding, Contract
from model_registry.schema import offering_id
from protocols.embeddings import EmbeddingPlan
from test_alias_graph import ROOT, A, B, alias
from test_routing import DATA, config


@pytest.mark.parametrize(
    "windows,expected",
    [
        ([], False),
        ([{"used_percent": 79}], True),
        ([{"used_percent": 80}], False),
        ([{"used_percent": 0, "resets_at": 1}], False),
        ([{"limit": 10, "remaining": 3}], True),
        ([{"limit": 10, "remaining": 2}], False),
        ([{"used_percent": 10}, {"remaining": 8}], False),
    ],
)
def test_every_window_must_leave_strictly_more_than_the_reserve(windows, expected):
    report = {"checked_at": time.time(), "windows": windows}
    assert routing.reserve_available(report, "m", 20) is expected


def test_ordinary_usage_denial_expires_without_overriding_current_windows():
    report = {"checked_at": time.time(), "ordinary_usage_allowed": False}
    assert not routing.available_quota(report, "m")
    report["checked_at"] -= 301
    assert routing.available_quota(report, "m")
    report["windows"] = [{"remaining": 0, "resets_at": time.time() + 60}]
    assert not routing.available_quota(report, "m")


def test_exhausted_capacity_is_retryable():
    candidate = routing.Candidate(
        connection="a",
        target="a",
        model="m",
        status="excluded",
        reason="Connection busy",
    )
    with pytest.raises(HTTPException) as failure:
        routing.check_exclusions([candidate], {}, {}, {}, 0, catalogs=[{"m"}])
    assert failure.value.status_code == 429
    assert failure.value.detail == "provider_busy"


@pytest.mark.parametrize(
    "settings,options,metrics,reason",
    [
        ({"min_quality": 50}, {}, {}, "Quality unknown or below minimum"),
        ({}, {}, {"context": 199}, "Request exceeds model limits"),
        ({}, {"stream": True}, {"streaming": False}, "Streaming unsupported"),
        (
            {"max_web_operations": 1},
            {"web_search_options": {}},
            {},
            "Web operations unobservable",
        ),
        (
            {"require_search": True},
            {"web_search_options": {}},
            {},
            "Requires a verifiable web search",
        ),
        (
            {"reasoning_effort": "high"},
            {"reasoning_effort": "low"},
            {},
            "Unsupported reasoning effort",
        ),
    ],
)
def test_ranking_refuses_to_silently_weaken_limits(settings, options, metrics, reason):
    cfg = config(**settings)
    info = {"values": metrics, "sources": dict.fromkeys(metrics, "Provider")}
    rows = routing.rank(
        cfg.aliases["test"],
        cfg,
        {"a": {"m"}, "b": {"m"}},
        {"a": {"insights": {"m": info}}},
        {**DATA, **options},
        100,
        100,
        context=routing.RankingContext(project=cfg.projects["app"]),
    )
    row = next(c for c in rows if c.connection == "a")
    assert row.status == "excluded"
    assert row.reason == reason


def test_vector_size_is_checked_against_the_selected_catalog_offering():
    key = offering_id("openai", False, "m")
    contract = Contract("rev", "openai", "m", key, "embedding", True, dimensions=8)
    binding = Binding("a", "openai", False, {key: contract})
    cfg = config()
    rows = routing.rank(
        cfg.aliases["test"],
        cfg,
        {"a": {"m"}},
        {},
        {"_embedding": EmbeddingPlan(12, 6, 9, False)},
        12,
        0,
        context=routing.RankingContext(registered={"a": binding}),
    )
    assert {c.connection: c.reason for c in rows} == {
        "a": "Unsupported embedding dimensions",
        "b": "Connection not granted",
    }


def test_child_can_require_valid_json_and_skip_a_missing_primary():
    cfg = config()
    cfg.aliases["workers"] = alias(A, B, validate_output=True)
    root = alias(ROOT)
    data = {
        **DATA,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "test", "schema": {"type": "string"}},
        },
    }
    rows = routing.rank(root, cfg, {"a": {"other"}, "b": {"m"}}, {}, data, 1, 1)
    assert [(r.connection, r.status) for r in rows] == [
        ("b", "selected"),
        ("a", "excluded"),
    ]
    assert rows[1].reason == "Model unavailable"


def test_parent_latency_rule_excludes_the_entire_unmeasured_branch():
    cfg = config()
    cfg.aliases["workers"] = alias(A, B)
    root = alias(ROOT, strategy="fastest")
    rows = routing.rank(root, cfg, {"a": {"m"}, "b": {"m"}}, {}, DATA, 1, 1)
    assert len(rows) == 2
    assert all(
        c.status == "excluded" and c.reason == "Latency unknown or stale" for c in rows
    )


def test_expanded_catalog_is_bounded_even_when_models_are_disabled():
    cfg = config()
    models = {f"m{i}" for i in range(16385)}
    with pytest.raises(HTTPException) as failure:
        routing.rank(
            cfg.aliases["test"],
            cfg,
            {"a": models},
            {},
            DATA,
            1,
            1,
            context=routing.RankingContext(policy=SimpleNamespace(models=[])),
        )
    assert failure.value.status_code == 400
    assert failure.value.detail == "alias_catalog_too_large"


async def test_price_snapshot_eviction_favors_recently_used_workspaces(monkeypatch):
    reads = AsyncMock(side_effect=lambda engine, owner, *rest: {"a": {"owner": owner}})
    monkeypatch.setattr(routing, "snapshot", reads)
    snapshots = routing.Snapshots()
    for owner in [*range(8), 0, 8, 0, 1]:
        meter = SimpleNamespace(owner=str(owner), revision=1, engine=None)
        prices = await snapshots.get(meter, ["a"], {}, prices_only=True)
        assert prices["a"]["owner"] == str(owner)
    assert [call.args[1] for call in reads.await_args_list] == [
        *map(str, range(9)),
        "1",
    ]
