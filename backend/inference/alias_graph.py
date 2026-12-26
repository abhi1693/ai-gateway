"""Bounded workspace alias graphs. Only the selected branch consumes a turn."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from config.settings import (
    MAX_DEPTH,
    MAX_LEAVES,
    ROTATING,
    Alias,
    RequestLimits,
    Settings,
)

if TYPE_CHECKING:
    from typing import Any

    from config.settings import AliasTarget
    from inference.routing import Candidate
    from sqlalchemy.ext.asyncio import AsyncEngine
    from sqlmodel.ext.asyncio.session import AsyncSession

# Inference and validation share one clock and one running usage count.
# No branch can reset an ancestor's ceilings.
CEILINGS = (
    *RequestLimits.model_fields,
    "failover_attempts",
    "max_cost_usd",
    "max_output_tokens",
    "max_latency_ms",
)
FLOORS = ("min_context", "min_quality", "min_success_pct", "quota_reserve_pct")
SWITCHES = (
    "streaming",
    "image_generation",
    "image_editing",
    "image_references",
    "image_mask",
    "allow_reasoning",
    "failover_enabled",
    "retry_rate_limits",
    "retry_ambiguous",
    "session_affinity",
)


class GraphError(ValueError):
    """Safe, credential-free feedback for a workspace alias edit."""


def _visit(
    aliases: dict[str, Alias],
    sizes: dict[str, tuple[int, int]],
    name: str,
    trail: tuple[str, ...],
) -> tuple[int, int]:
    if name in trail:
        raise GraphError("Circular alias reference")
    if name not in aliases:
        raise GraphError("Unknown child alias")
    if len(trail) >= MAX_DEPTH:
        raise GraphError(f"Aliases may be nested at most {MAX_DEPTH} levels")
    node = aliases[name]
    if trail and (
        node.decision or node.evaluator or node.task_rules or node.strategy == "canary"
    ):
        # A nested selector must never silently issue a classifier/reviewer
        # call, change the evaluation cohort or bypass a task restriction.
        raise GraphError(
            "Keep decision models, evaluators, task rules and rollouts on the entry alias"
        )
    if name in sizes:
        depth, count = sizes[name]
        if depth + len(trail) > MAX_DEPTH:
            raise GraphError(f"Aliases may be nested at most {MAX_DEPTH} levels")
        return depth, count
    depth, count = 1, 0
    for target in node.targets:
        if target.alias:
            height, size = _visit(aliases, sizes, target.alias, (*trail, name))
            depth = max(depth, 1 + height)
            count += size
        else:
            count += 1
    if count > MAX_LEAVES:
        raise GraphError(f"An alias can expand to at most {MAX_LEAVES} targets")
    sizes[name] = depth, count
    return depth, count


def validate(aliases: dict[str, Alias]) -> None:
    """Check disabled edges too. Enabling one must never create a cycle."""
    sizes: dict[str, tuple[int, int]] = {}

    for name in aliases:
        _visit(aliases, sizes, name, ())


def _combined_limits(parent: Alias, child: Alias) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for fields, op in ((CEILINGS, min), (FLOORS, max)):
        for field in fields:
            values = (getattr(parent, field), getattr(child, field))
            updates[field] = op((v for v in values if v is not None), default=None)
    if child.retry_on is not None:
        updates["retry_on"] = [
            cause
            for cause in child.retry_on
            if parent.retry_on is None or cause in parent.retry_on
        ]
    for key in SWITCHES:
        updates[key] = getattr(parent, key) and getattr(child, key)
    for key in (
        "strict_limits",
        "validate_output",
        "require_search",
        "send_schema",
        "require_search_query",
    ):
        updates[key] = getattr(parent, key) or getattr(child, key)
    return updates


def _merge_permissions(parent: Alias, child: Alias, updates: dict[str, Any]) -> None:
    if (
        parent.search_provider
        and child.search_provider
        and parent.search_provider != child.search_provider
    ):
        raise GraphError("Conflicting search providers")
    updates["search_provider"] = parent.search_provider or child.search_provider
    for key in ("web_search", "structured_output"):
        a, b = getattr(parent, key), getattr(child, key)
        if a != "allow" and b != "allow" and a != b:
            raise GraphError("Conflicting alias permissions")
        updates[key] = a if a != "allow" else b
    if (updates["require_search"] and updates["web_search"] == "deny") or (
        (updates["require_search"] or updates["web_search"] == "enable")
        and (updates["max_web_operations"] == 0 or updates["max_searches"] == 0)
    ):
        raise GraphError("Conflicting alias search requirements")


def _merge_validation(parent: Alias, child: Alias, updates: dict[str, Any]) -> None:
    if child.output_schema is not None:
        if (
            parent.output_schema is not None
            and parent.output_schema != child.output_schema
        ):
            raise GraphError("Conflicting alias schemas")
        updates["output_schema"] = child.output_schema
    updates["checks"] = [*parent.checks, *child.checks]
    if updates["structured_output"] == "deny" and (
        updates["checks"]
        or parent.output_schema is not None
        or child.output_schema is not None
    ):
        raise GraphError("Conflicting alias validation requirements")


def combine(parent: Alias, child: Alias) -> Alias:
    updates = _combined_limits(parent, child)
    _merge_permissions(parent, child, updates)
    _merge_validation(parent, child, updates)
    combined = parent.model_copy(update=updates)
    if "output_schema" in updates:
        combined.__dict__.pop("output_validator", None)
    return combined


@dataclass(frozen=True, slots=True)
class Leaf:
    path: tuple[str, ...]
    positions: tuple[int, ...]
    connection: str
    model: str | None
    policy: Alias

    def allows(self, model: str) -> bool:
        return self.model is None or self.model == model


@dataclass(frozen=True, slots=True)
class _Branch:
    path: tuple[str, ...]
    positions: tuple[int, ...]
    policy: Alias
    model: str | None = None
    effort: str | None = None

    def select(self, node: Alias, target: AliasTarget, index: int) -> _Branch | None:
        if self.model and target.model and target.model != self.model:
            return None
        local = target.reasoning_effort or node.reasoning_effort
        if local and self.effort and local != self.effort:
            return None
        required = local or self.effort
        if required and not self.policy.allow_reasoning:
            return None
        return _Branch(
            self.path,
            (*self.positions, index),
            self.policy,
            target.model or self.model,
            required,
        )

    def child(self, name: str, node: Alias) -> _Branch:
        return _Branch(
            (*self.path, name),
            self.positions,
            combine(self.policy, node),
            self.model,
            self.effort,
        )

    def leaf(self, connection: str) -> Leaf:
        policy = self.policy
        if self.effort != policy.reasoning_effort:
            policy = policy.model_copy(update={"reasoning_effort": self.effort})
        return Leaf(self.path, self.positions, connection, self.model, policy)


class _Expansion:
    def __init__(self, cfg: Settings, include_disabled: bool) -> None:
        self.cfg = cfg
        self.include_disabled = include_disabled
        self.found: list[Leaf] = []

    def walk(self, node: Alias, branch: _Branch) -> None:
        if not self.include_disabled and not node.enabled:
            return
        for index, target in enumerate(node.targets):
            if not self.include_disabled and not target.enabled:
                continue
            selected = branch.select(node, target, index)
            if selected is not None:
                self.expand(target, selected)

    def expand(self, target: AliasTarget, branch: _Branch) -> None:
        if target.alias:
            child = self.cfg.aliases[target.alias]
            if self.include_disabled or child.enabled:
                self.walk(child, branch.child(target.alias, child))
            return
        if target.connection is None:
            raise GraphError("Alias target missing a provider connection")
        self.found.append(branch.leaf(target.connection))
        if len(self.found) > MAX_LEAVES:
            raise GraphError("Too many expanded alias targets")


def leaves(
    cfg: Settings, root: Alias, name: str = "", *, include_disabled: bool = False
) -> list[Leaf]:
    """Expand account/model pairs exactly. A parent pin can only narrow a child."""
    expansion = _Expansion(cfg, include_disabled)
    expansion.walk(root, _Branch((name,), (), root))
    return expansion.found


def fingerprint(node: Alias) -> str:
    payload = [node.strategy, [t.model_dump() for t in node.targets]]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def smooth(
    node: Alias, available: Iterable[int], previous: dict[str, int]
) -> tuple[int, dict[str, int]]:
    """Smooth weighted round-robin with deterministic ties and no catch-up bursts."""
    weights = {i: node.targets[i].weight for i in sorted(available)}
    scores = {i: previous.get(str(i), 0) + weight for i, weight in weights.items()}
    selected = max(scores, key=scores.__getitem__)
    scores[selected] -= sum(weights.values())
    return selected, {str(i): v for i, v in scores.items()}


async def _rotation_index(
    session: AsyncSession,
    owner: str,
    key: str,
    current: Alias,
    groups: dict[int, list[Candidate]],
) -> int:
    from storage import database as db

    rotate_turn = current.strategy in ROTATING or (
        current.weighted_fallbacks and 0 not in groups
    )
    if not rotate_turn or len(groups) == 1:
        return next(iter(groups))
    marker = fingerprint(current)
    cursor = await session.get(db.AliasRotation, (owner, key))
    prior = cursor.scores if cursor and cursor.fingerprint == marker else {}
    index, scores = smooth(current, groups, prior)
    if not cursor:
        cursor = db.AliasRotation(
            owner=owner, name=key, fingerprint=marker, scores=scores
        )
        session.add(cursor)
    else:
        cursor.fingerprint = marker
        cursor.scores = scores
    return index


async def rotate(
    engine: AsyncEngine,
    owner: str,
    name: str,
    root: Alias,
    cfg: Settings,
    rows: list[Candidate],
) -> None:
    """Select only on the winning path. Workers share and serialize each cursor.

    A single workspace advisory lock avoids lock-order inversions between DAG
    branches. No provider, catalog or admission I/O occurs in this transaction.
    """
    from sqlalchemy import text
    from sqlmodel.ext.asyncio.session import AsyncSession

    eligible = [r for r in rows if r.status != "excluded"]
    if not eligible or not any(
        node.strategy in ROTATING or node.weighted_fallbacks
        for r in eligible
        for node in (root, *(cfg.aliases[n] for n in r.alias_path[1:]))
    ):
        return
    async with AsyncSession(engine) as s, s.begin():
        await s.scalar(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:owner, 94501))"),
            params={"owner": owner},
        )
        current, key = root, name
        for depth in range(MAX_DEPTH):
            groups: dict[int, list[Candidate]] = defaultdict(list)
            for row in eligible:
                groups[row.positions[depth]].append(row)
            index = await _rotation_index(s, owner, key, current, groups)
            eligible = groups[index]
            child = current.targets[index].alias
            if not child:
                break
            current, key = cfg.aliases[child], child
    winner = eligible[0]
    rows[0].status = "eligible"
    rows.remove(winner)
    winner.status = "selected"
    rows.insert(0, winner)
