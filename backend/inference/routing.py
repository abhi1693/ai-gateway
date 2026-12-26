"""Deterministic chat aliases. Ranking never executes inference or expands grants."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Container
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from weakref import WeakValueDictionary

from catalog_sync import insights
from catalog_sync.model_facts import SyncSettings, identity
from config.settings import ROTATING, SEQUENTIAL, FeaturePolicy, Strict
from costs import budgets, ledger
from fastapi import HTTPException
from inference import affinity, alias_graph, policies, searxng
from inference.pool import matches, quota_delay
from media import content_files, image_inputs
from protocols import codex_chat
from pydantic import Field
from sqlalchemy import bindparam, null, select
from sqlalchemy.orm import load_only
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping

    from config.settings import Alias, Project, Settings
    from costs.models import CostBudget, CostPeriod
    from identity.token_policy import Meter, Policy
    from inference.execution import Execution
    from inference.intent import Assessment
    from inference.pool import Account, Pool
    from model_registry.resolve import Binding
    from sqlalchemy.ext.asyncio import AsyncEngine

    SnapshotKey = tuple[str, int, tuple[str, ...]]
    PendingKey = tuple[asyncio.AbstractEventLoop, AsyncEngine, SnapshotKey]
    Availability = tuple[
        dict[str, dict[str, Any] | None], dict[str, list["CircuitSnapshot"]]
    ]
    Financial = Callable[["Candidate", Decimal | None, str | None], str | None]
    Capabilities = Callable[[str, str, dict[str, Any], Alias], str | None]

SUBSCRIPTION_BUDGET_UNAVAILABLE = "Subscription budget reached or unknown"
UNSUPPORTED_REASONING = "Unsupported reasoning effort"
CONNECTION_COOLING_DOWN = "Connection cooling down"
QUOTA_EXHAUSTED = "Quota exhausted"


class CircuitSnapshot(NamedTuple):
    model: str
    retry_at: float
    probes: dict[str, float]


BALANCED = {
    "quality": 30,
    "cost": 25,
    "latency": 20,
    "reliability": 15,
    "throughput": 10,
}
METRIC = {
    "lowest_cost": "cost",
    "fastest": "latency",
    "highest_quality": "quality",
    "highest_throughput": "throughput",
}


class Candidate(Strict):
    step: int | None = None
    positions: list[int] = Field(default_factory=list)
    alias_path: list[str] = Field(default_factory=list)
    reasoning_effort: str | None = None
    connection: str
    target: str
    model: str
    status: Literal["eligible", "excluded", "selected"] = "eligible"
    reason: str = ""
    score: float | None = None
    subscription: bool = False
    metrics: dict[str, float] = Field(default_factory=dict)
    # Parent scoring can replace the human-readable reason. Preserve this
    # decision independently so a cold performance fallback cannot be reused.
    budget_delay: int | None = Field(default=None, exclude=True)
    performance_fallback: bool = Field(default=False, exclude=True)


def requested(data: dict[str, Any]) -> dict[str, bool]:
    fmt = data.get("response_format")
    return {
        **image_inputs.requested(data),
        "web_search": "web_search_options" in data,
        "structured_output": fmt is not None and fmt != {"type": "text"},
        "streaming": bool(data.get("stream")),
        "reasoning_effort": "reasoning_effort" in data,
    }


def grants(cfg: Settings, project: Project) -> set[str]:
    return {n for n in project.providers if n != "codex"} | {
        n
        for n in cfg.accounts
        if "codex" in project.providers and matches(n, project.pin)
    }


async def snapshot(
    engine: AsyncEngine,
    owner: str,
    revision: int,
    names: Collection[str],
    quotas: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    async with AsyncSession(engine) as session:
        row = await session.get(
            db.Workspace,
            owner,
            options=[
                load_only(
                    db.attribute(db.Workspace.revision),
                    db.attribute(db.Workspace.config),
                )
            ],
        )
        if not row or row.revision != revision:
            raise HTTPException(409, "Workspace changed. Reload and retry.")
    items = [{"source": "provider/" + n} for n in sorted(names)]
    enriched = await insights.enrich(
        engine, row, items, quotas, SyncSettings(), ranking=True
    )
    return {
        n: {**item, "subscription": identity(row.config, n)[1]}
        for n, item in zip(sorted(names), enriched, strict=True)
    }


AVAILABILITY = (
    select(
        col(db.Workspace.revision),
        col(db.ConnectionUsage.name),
        col(db.ConnectionUsage.activity)["quota"],
        null().label("model"),
        null().label("retry_at"),
        null().label("probes"),
    )
    .outerjoin(
        db.ConnectionUsage,
        (col(db.ConnectionUsage.owner) == col(db.Workspace.id))
        & col(db.ConnectionUsage.name).in_(bindparam("names", expanding=True)),
    )
    .where(col(db.Workspace.id) == bindparam("owner_id"))
    # One fresh snapshot for quotas and circuit state, even on a warm cache.
    .union_all(
        select(
            col(db.ProviderCircuit.revision),
            col(db.ProviderCircuit.connection),
            null(),
            col(db.ProviderCircuit.model),
            col(db.ProviderCircuit.retry_at),
            col(db.ProviderCircuit.probes),
        ).where(
            col(db.ProviderCircuit.owner) == bindparam("owner_id"),
            col(db.ProviderCircuit.revision) == bindparam("revision"),
            col(db.ProviderCircuit.connection).in_(bindparam("names", expanding=True)),
            col(db.ProviderCircuit.retry_at) > 0,
        )
    )
)


class Snapshots:
    """Small configuration-local cache. Never cache token grants or quota decisions."""

    def __init__(self) -> None:
        from collections import OrderedDict

        self.cache: OrderedDict[
            SnapshotKey, tuple[float, dict[str, dict[str, Any]]]
        ] = OrderedDict()
        self.locks: WeakValueDictionary[SnapshotKey, asyncio.Lock] = (
            WeakValueDictionary()
        )
        self.pending_reads: dict[PendingKey, asyncio.Task[Availability]] = {}

    async def _availability(
        self, engine: AsyncEngine, key: SnapshotKey
    ) -> Availability:
        # Only callers already waiting when the statement starts may share its
        # snapshot. A later retry must see any new quota or circuit writes.
        loop = asyncio.get_running_loop()
        pending = (loop, engine, key)
        task = self.pending_reads.get(pending)
        if task is None:
            task = loop.create_task(self._read_availability(pending))
            self.pending_reads[pending] = task

            def finished(done: asyncio.Task[Availability]) -> None:
                # Checkout may fail before the statement starts. Never remove
                # a subsequent read, even if every original waiter disconnected.
                if self.pending_reads.get(pending) is done:
                    del self.pending_reads[pending]
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _read_availability(self, pending: PendingKey) -> Availability:
        _, engine, (owner, revision, names) = pending
        async with engine.connect() as connection:
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            self.pending_reads.pop(pending, None)
            rows = (
                await connection.execute(
                    AVAILABILITY,
                    {
                        "owner_id": owner,
                        "names": names,
                        "revision": revision,
                    },
                )
            ).all()
        quotas: dict[str, dict[str, Any] | None] = {}
        circuits: dict[str, list[CircuitSnapshot]] = {}
        if not rows or any(row.revision != revision for row in rows):
            raise HTTPException(409, "workspace_changed")
        for row in rows:
            if row.model is not None:
                circuits.setdefault(row.name, []).append(
                    CircuitSnapshot(row.model, row.retry_at, row.probes)
                )
            elif row.name is not None:
                quotas[row.name] = row[2]
        return quotas, circuits

    async def for_ranking(
        self,
        run: Execution,
        meter: Meter,
        names: Collection[str],
        accounts: Mapping[str, Account],
        pool: Pool | None,
    ) -> tuple[dict[str, dict[str, Any]], list[tuple[CostBudget, CostPeriod]]]:
        """Refresh account quotas and budget rules together on every ranking pass."""
        start = time.monotonic()
        await asyncio.gather(*(account.refresh() for account in accounts.values()))
        details = await self.get(meter, names, reports(pool) if accounts else {})
        run.phase("metadata", start)
        rules = await budgets.restrictions(meter) if meter.enforced else []
        return details, rules

    async def get(
        self,
        meter: Meter,
        names: Collection[str],
        quotas: dict[str, Any],
        *,
        prices_only: bool = False,
    ) -> dict[str, dict[str, Any]]:
        key = (meter.owner, meter.revision, tuple(sorted(names)))
        # Serialize cache fills only. Live availability stays outside this lock.
        async with self.locks.setdefault(key, asyncio.Lock()):
            item = self.cache.get(key)
            now = time.time()
            if not item or item[0] <= now:
                details = await snapshot(
                    meter.engine, meter.owner, meter.revision, names, quotas
                )
                deadline = min(
                    [now + 5]
                    + [
                        expiry
                        for v in details.values()
                        for info in v.get("insights", {}).values()
                        for expiry in info.get("expires", [])
                        if expiry > int(now)
                    ]
                )
                self.cache[key] = (deadline, details)
                self.cache.move_to_end(key)
                if len(self.cache) > 8:
                    self.cache.popitem(last=False)
            else:
                details = item[1]
                self.cache.move_to_end(key)
        # Direct requests consult these public/model facts only to estimate
        # cost. Authorization still happens in the admission transaction.
        if prices_only:
            return details
        fresh, circuits = await self._availability(meter.engine, key)
        return {
            n: {
                **v,
                "quota": quotas.get(n) or fresh.get(n),
                "circuits": circuits.get(n, ()),
            }
            for n, v in details.items()
        }


def reserve_available(
    report: dict[str, Any] | None, model: str, reserve: float
) -> bool:
    if not reserve:
        return True
    if (
        not report
        or report.get("model") not in (None, model)
        or time.time() - report["checked_at"] >= 300
    ):
        return False
    windows = report.get("windows", [])
    if not windows:
        return False
    for w in windows:
        if w.get("resets_at") and w["resets_at"] <= time.time():
            return False
        if w.get("used_percent") is not None:
            if 100 - w["used_percent"] <= reserve:
                return False
        elif (
            not w.get("limit")
            or w.get("remaining") is None
            or 100 * w["remaining"] <= reserve * w["limit"]
        ):
            return False
    return True


def available_quota(report: dict[str, Any] | None, model: str) -> bool:
    if not report or report.get("model") not in (None, model):
        return True
    now = time.time()
    if (
        report.get("ordinary_usage_allowed") is False
        and now - report["checked_at"] < 300
    ):
        return False
    for w in report.get("windows", []):
        exhausted = (w.get("used_percent") or 0) >= 100 or w.get("remaining") == 0
        if exhausted and (w.get("resets_at") or report["checked_at"] + 300) > now:
            return False
    return True


_SKIP_REASONS = {
    CONNECTION_COOLING_DOWN: "circuit_open",
    "Connection busy": "provider_busy",
    SUBSCRIPTION_BUDGET_UNAVAILABLE: "quota_exhausted",
    QUOTA_EXHAUSTED: "quota_exhausted",
    "Subscription unavailable": "codex_unavailable",
    "Model unavailable": "model_unavailable",
}


def skip_reason(rows: Iterable[Candidate], selected: Candidate) -> str | None:
    if not any(selected.positions):
        return None
    for row in rows:
        if row.status != "excluded" or row.positions >= selected.positions:
            continue
        if cause := _SKIP_REASONS.get(row.reason):
            return cause
    return None


async def select_candidate(
    run: Execution,
    meter: Meter,
    alias: Alias,
    cfg: Settings,
    rows: list[Candidate],
    details: dict[str, dict[str, Any]],
) -> Candidate:
    """Honor a viable session pin before advancing a shared rotation cursor."""
    selected = await affinity.select(run, rows)
    if selected is None:
        await alias_graph.rotate(
            meter.engine, meter.owner, run.report["requested"], alias, cfg, rows
        )
        selected = rows[0]
    run.skip_reason = (
        skip_reason(rows, selected) if not run.attempted and not run.pinned else None
    )
    run.answer_info = (
        details.get(selected.connection, {}).get("insights", {}).get(selected.model, {})
    )
    return selected


def _check_quota_exclusions(
    rows: list[Candidate],
    details: dict[str, dict[str, Any]],
    accounts: dict[str, Account],
    reserve: float,
) -> None:
    blocked_quota = [
        c
        for c in rows
        if c.reason
        in {
            SUBSCRIPTION_BUDGET_UNAVAILABLE,
            QUOTA_EXHAUSTED,
            "Quota below reserve or unknown",
        }
    ]
    if blocked_quota:
        delay = min(
            c.budget_delay
            or quota_retry_after(
                details[c.connection].get("quota"),
                c.model,
                reserve,
                (
                    limits.reset
                    if c.connection in accounts
                    and (limits := accounts[c.connection].limits)
                    else None
                ),
            )
            for c in blocked_quota
        )
        raise HTTPException(
            429, "quota_unavailable", headers={"Retry-After": str(delay)}
        )


def check_exclusions(
    rows: list[Candidate],
    cooling: dict[tuple[str, str], int],
    details: dict[str, dict[str, Any]],
    accounts: dict[str, Account],
    reserve: float,
    *,
    catalogs: Iterable[set[str] | None],
) -> None:
    """Report the highest-priority exclusion before the first dispatch."""
    if all(models is None for models in catalogs):
        raise HTTPException(503, "model_catalog_unavailable")
    if any(c.reason == CONNECTION_COOLING_DOWN for c in rows):
        delay = min(
            cooling.get((c.connection, c.model)) or cooling[(c.connection, "")]
            for c in rows
            if c.reason == CONNECTION_COOLING_DOWN
        )
        raise HTTPException(
            503, "provider_cooling_down", headers={"Retry-After": str(delay)}
        )
    if any(c.reason == "Connection busy" for c in rows):
        raise HTTPException(429, "provider_busy")
    _check_quota_exclusions(rows, details, accounts, reserve)
    if any(c.reason == UNSUPPORTED_REASONING for c in rows):
        raise HTTPException(400, "unsupported_reasoning_effort")
    for candidate in rows:
        if candidate.reason == "unsupported_validation_schema":
            raise HTTPException(400, candidate.reason)
        if candidate.reason in content_files.FILE_ERRORS:
            status = 403 if candidate.reason.endswith("_disabled") else 400
            raise HTTPException(status, candidate.reason)


def _window_blocks(w: dict[str, Any], reserve: float) -> bool:
    used = w.get("used_percent")
    remaining = w.get("remaining")
    return (used is not None and 100 - used <= reserve) or (
        remaining is not None and 100 * remaining <= reserve * (w.get("limit") or 0)
    )


def quota_retry_after(
    report: dict[str, Any] | None, model: str, reserve: float, reset: int | None = None
) -> int:
    """Wait for every blocking window on this account. Another account may recover sooner."""
    now = int(time.time())
    resets = [reset] if reset and reset > now else []
    if report and report.get("model") in (None, model):
        for w in report.get("windows", []):
            end = w.get("resets_at") or 0
            if end <= now:
                continue
            if _window_blocks(w, reserve):
                resets.append(end)
    return max(resets) - now if resets else 20


def current_values(info: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in info.get("values", {}).items()
        if info["sources"][k] not in info.get("stale", [])
    }


def _feature_issue(
    data: dict[str, Any], flags: dict[str, bool], values: dict[str, Any]
) -> str:
    for feature, used in requested(data).items():
        if not used:
            continue
        if not flags[feature]:
            if feature in image_inputs.FEATURES:
                return feature + "_disabled"
            return feature.replace("_", " ").capitalize() + " blocked"
        key = {
            "structured_output": "structured_outputs",
            "reasoning_effort": "reasoning",
        }.get(feature, feature)
        if key == "web_search" and searxng.requested(data):
            continue
        if values.get(key) is False:
            return key.replace("_", " ").capitalize() + " unsupported"
    return ""


def limit_issue(alias: Alias, values: dict[str, Any], inputs: int, outputs: int) -> str:
    if (
        alias.min_quality is not None
        and values.get("intelligence_index", -1) < alias.min_quality
    ):
        return "Quality unknown or below minimum"
    context = values.get("context")
    if alias.min_context and (context is None or context < alias.min_context):
        return "Context limit unknown or too small"
    if (
        (context and context < inputs + outputs)
        or values.get("input", inputs) < inputs
        or values.get("output", outputs) < outputs
    ):
        return "Request exceeds model limits"
    return ""


def _record_metrics(
    metrics: dict[str, float],
    values: dict[str, Any],
    stats: dict[str, Any],
    assessment: Assessment | None,
    flags: dict[str, bool],
) -> None:
    for field, value in (
        ("quality", values.get("intelligence_index")),
        ("latency", stats.get("duration_ms")),
        ("throughput", stats.get("output_per_second")),
        ("reliability", stats.get("success_pct")),
    ):
        if value is not None:
            metrics[field] = value
    if assessment:
        feature = {
            "reasoning": ("reasoning_effort", "reasoning"),
            "extraction": ("structured_output", "structured_outputs"),
            "research": ("web_search", "web_search"),
        }.get(assessment.task)
        if feature and flags[feature[0]] and values.get(feature[1]) is True:
            metrics["capability_match"] = 1


def _cost_issue(
    c: Candidate,
    alias: Alias,
    info: dict[str, Any],
    data: dict[str, Any],
    inputs: int,
    outputs: int,
    binding: Binding | None,
    financial: Financial | None,
    protocol: str | None,
    codex: bool,
) -> str:
    protocol = (
        "codex"
        if codex
        else protocol or (info.get("image_profile") or {}).get("image_backend")
    )
    pricing = ledger.calculator(
        binding, c.model, info, ledger.operation(data), data, protocol, time.time()
    )
    cost = (
        Decimal(0)
        if c.subscription
        else pricing.quote(inputs, outputs, unbounded=codex)
    )
    if financial and (rejection := financial(c, cost, pricing.issue)):
        return rejection
    if cost is not None:
        c.metrics["cost"] = float(cost)
    if alias.max_cost_usd is not None:
        if cost is None:
            return "Cost unknown or stale"
        if cost > Decimal(str(alias.max_cost_usd)):
            return "Estimated cost above limit"
    return ""


def _quota_issue(
    c: Candidate, alias: Alias, cfg: Settings, item: dict[str, Any]
) -> str:
    model = c.model
    if (profile := cfg.accounts.get(c.connection)) and profile.quota_caps:
        c.budget_delay = quota_delay(profile.quota_caps, item.get("quota"))
        if c.budget_delay:
            return SUBSCRIPTION_BUDGET_UNAVAILABLE
    if not available_quota(item.get("quota"), model):
        return QUOTA_EXHAUSTED
    if not reserve_available(item.get("quota"), model, alias.quota_reserve_pct):
        return "Quota below reserve or unknown"
    return ""


def _requires_search(
    alias: Alias,
    cfg: Settings,
    c: Candidate,
    data: dict[str, Any],
    protocol: str | None,
) -> bool:
    codex = c.connection in cfg.accounts
    return (
        alias.require_search
        and not searxng.requested(data)
        and not (
            protocol == "responses"
            and c.connection in cfg.providers
            and cfg.providers[c.connection].openai_api
        )
        and (not codex or "web_search_options" not in data)
    )


def _request_size_issue(
    alias: Alias,
    values: dict[str, Any],
    data: dict[str, Any],
    model: str,
    binding: Binding | None,
    inputs: int,
    outputs: int,
) -> str:
    # Context limits apply per vector. Cost and budget checks cover the batch.
    length = inputs
    if plan := data.get("_embedding"):
        if not plan.supported(binding, model):
            return "Unsupported embedding dimensions"
        length = plan.longest
    return limit_issue(alias, values, length, outputs)


def evaluate(
    c: Candidate,
    alias: Alias,
    cfg: Settings,
    item: dict[str, Any],
    info: dict[str, Any],
    data: dict[str, Any],
    inputs: int,
    outputs: int,
    assessment: Assessment | None,
    binding: Binding | None = None,
    financial: Financial | None = None,
    protocol: str | None = None,
    *,
    replay: bool = False,
) -> str:
    model = c.model
    if not replay and (issue := _quota_issue(c, alias, cfg, item)):
        return issue
    if (
        (alias.max_web_operations or alias.max_searches)
        and "web_search_options" in data
        and not searxng.requested(data)
        and c.connection not in cfg.accounts
    ):
        return "Web operations unobservable"
    flags = cfg.features.get(c.connection, FeaturePolicy()).effective(model)
    values = current_values(info)
    if issue := _feature_issue(data, flags, values):
        return issue
    codex = c.connection in cfg.accounts
    if _requires_search(alias, cfg, c, data, protocol):
        return "Requires a verifiable web search"
    if issue := _request_size_issue(
        alias, values, data, model, binding, inputs, outputs
    ):
        return issue
    stats = info.get("windows", {}).get("24h", {})
    if stats.get("success_pct") == 0 and alias.strategy in (
        "fastest",
        "highest_throughput",
    ):
        return "No successful requests in 24h"
    _record_metrics(c.metrics, values, stats, assessment, flags)
    if not replay:
        issue = _cost_issue(
            c, alias, info, data, inputs, outputs, binding, financial, protocol, codex
        )
        if issue:
            return issue
    return performance_issue(alias, c.metrics)


def performance_issue(alias: Alias, metrics: dict[str, float]) -> str:
    if alias.max_latency_ms is not None and (
        "latency" not in metrics or metrics["latency"] > alias.max_latency_ms
    ):
        return "Mean latency unavailable or above limit"
    if (
        alias.min_success_pct is not None
        and metrics.get("reliability", -1) < alias.min_success_pct
    ):
        return "Success rate unavailable or below limit"
    return ""


def _codex_error(
    leaves: Iterable[alias_graph.Leaf],
    cfg: Settings,
    catalogs: Container[str],
    data: dict[str, Any],
) -> bool:
    if any(t.connection in cfg.accounts and t.connection in catalogs for t in leaves):
        try:
            codex_chat.translate(data, "validation")
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            return True
    return False


@dataclass
class _RequestOptions:
    """Cache schema validation only for this ranking request."""

    root_validates: bool
    schema_valid: bool | None = None

    def _validate_schema(self, effective: Alias, schema: dict[str, Any]) -> None:
        if self.schema_valid is None:
            try:
                policies.validator(effective, schema)
                self.schema_valid = True
            except (ValueError, TypeError, RecursionError, ArithmeticError):
                self.schema_valid = False

    def prepare(
        self,
        effective: Alias,
        data: dict[str, Any],
        project: Project | None,
        search_provider: str | None,
    ) -> tuple[dict[str, Any], str | None, int]:
        options_data = dict(data)
        effort = effective.reasoning_effort
        issue = None
        if project:
            try:
                policies.apply(
                    effective,
                    options_data,
                    project,
                    task=True,
                    search_provider=search_provider,
                )
            except HTTPException as e:
                issue = e.detail
        # A child can opt into validating the caller's generation schema.
        # Compile it at most once per ranking, even across hundreds of paths.
        if (
            not issue
            and (effective.validate_output or effective.structured_output == "require")
            and not self.root_validates
            and (schema := policies.generation_schema(data.get("response_format")))
            is not None
        ):
            self._validate_schema(effective, schema)
            if not self.schema_valid:
                issue = "unsupported_validation_schema"
        if effort and options_data.setdefault("reasoning_effort", effort) != effort:
            issue = UNSUPPORTED_REASONING
        reserve = (
            searxng.RESERVE
            if searxng.requested(options_data) and not searxng.requested(data)
            else 0
        )
        return options_data, issue, reserve


@dataclass
class _Eligibility:
    catalogs: Mapping[str, set[str] | None]
    registered: dict[str, Binding]
    disabled: dict[str, list[str]]
    granted_models: set[str] | None
    attempted: Container[tuple[str, str, str | None]]
    next_step: int

    def models_for(
        self, leaf: alias_graph.Leaf, replay: Candidate | None
    ) -> tuple[Container[str], Collection[str]]:
        if replay and (
            list(leaf.path) != replay.alias_path
            or list(leaf.positions) != replay.positions
            or leaf.connection != replay.connection
            or not leaf.allows(replay.model)
        ):
            return set(), ()
        catalog = self.catalogs.get(leaf.connection)
        eligible = (
            catalog
            if isinstance(catalog, (set, frozenset, dict))
            else set(catalog or ())
        )
        pinned = replay.model if replay else leaf.model
        # Preserve one exclusion row for a missing or empty catalog.
        return eligible, (pinned,) if pinned else sorted(eligible or {""})

    def issue(self, c: Candidate, eligible: Container[str]) -> str:
        name, model = c.connection, c.model
        if name not in self.catalogs:
            return "Connection not granted"
        if self.catalogs[name] is None:
            return "Catalog unavailable"
        if model not in eligible or (
            name in self.registered and not self.registered[name].compatible(model)
        ):
            return "Model unavailable"
        if model in self.disabled.get(name, ()):
            return "Model disabled"
        if self.granted_models is not None and model not in self.granted_models:
            return "Model not granted"
        if (name, model, c.reasoning_effort) in self.attempted or (
            c.step is not None and c.step < self.next_step
        ):
            return "Already attempted"
        return ""

    def request_issue(
        self,
        c: Candidate,
        eligible: Container[str],
        issue: str | None,
        capabilities: Capabilities | None,
        data: dict[str, Any],
        effective: Alias,
        codex_unsupported: bool,
    ) -> str:
        if reason := self.issue(c, eligible) or issue:
            return reason
        if capabilities and (
            issue := capabilities(c.connection, c.model, data, effective)
        ):
            return issue
        return "Unsupported Codex request options" if codex_unsupported else ""


def _primary_required(
    alias: Alias, cfg: Settings, leaf: alias_graph.Leaf, next_step: int
) -> bool:
    return any(
        node.require_primary and position != (next_step if depth == 0 else 0)
        for depth, (node, position) in enumerate(
            zip(
                (alias, *(cfg.aliases[k] for k in leaf.path[1:])),
                leaf.positions,
                strict=True,
            )
        )
    )


@dataclass(frozen=True, kw_only=True)
class RankingContext:
    assessment: Assessment | None = None
    disabled: dict[str, list[str]] | None = None
    policy: Policy | None = None
    next_step: int = 0
    capacity: Callable[[str], int] | None = None
    capabilities: Capabilities | None = None
    registered: dict[str, Binding] | None = None
    financial: Financial | None = None
    protocol_for: Callable[[str, str, dict[str, Any]], str] | None = None
    alias_name: str = ""
    attempted: Container[tuple[str, str, str | None]] = ()
    search_provider: str | None = None
    project: Project | None = None
    replay: Candidate | None = None


@dataclass
class _Ranking:
    alias: Alias
    cfg: Settings
    details: dict[str, dict[str, Any]]
    data: dict[str, Any]
    inputs: int
    outputs: int
    context: RankingContext
    eligibility: _Eligibility
    request: _RequestOptions
    codex_error: bool
    root_options: tuple[dict[str, Any], str | None, int] | None = None

    def _leaf_options(
        self, leaf: alias_graph.Leaf
    ) -> tuple[dict[str, Any], str | None, int, bool, int]:
        alias, cfg, context = self.alias, self.cfg, self.context
        effective, name = leaf.policy, leaf.connection
        # Leaves without child policies or effort overrides share the same
        # read-only request options. Eligibility and costs remain per model.
        if effective is alias and self.root_options is not None:
            options_data, issue, reserve = self.root_options
        else:
            options_data, issue, reserve = self.request.prepare(
                effective, self.data, context.project, context.search_provider
            )
            if effective is alias:
                self.root_options = options_data, issue, reserve
        if _primary_required(alias, cfg, leaf, context.next_step):
            issue = "Primary required"
        codex_unsupported = name in cfg.accounts and (
            self.codex_error or bool(options_data.keys() - codex_chat.FIELDS)
        )
        out = options_data.get(
            "max_tokens", options_data.get("max_completion_tokens", self.outputs)
        )
        return options_data, issue, reserve, codex_unsupported, out

    def add_leaf(self, leaf: alias_graph.Leaf, rows: list[Candidate]) -> None:
        context = self.context
        eligibility = self.eligibility
        name = leaf.connection
        eligible, options = eligibility.models_for(leaf, context.replay)
        if not options:
            return
        effective = leaf.policy
        item = self.details.get(name, {})
        options_data, issue, reserve, codex_unsupported, out = self._leaf_options(leaf)
        for model in options:
            c = Candidate(
                step=leaf.positions[0] if self.alias.strategy in SEQUENTIAL else None,
                positions=list(leaf.positions),
                alias_path=list(leaf.path),
                reasoning_effort=options_data.get("reasoning_effort"),
                connection=name,
                target=name,
                model=model,
                subscription=item.get("subscription", False),
            )
            rows.append(c)
            if len(rows) > 16384:
                raise HTTPException(400, "alias_catalog_too_large")
            reason = eligibility.request_issue(
                c,
                eligible,
                issue,
                context.capabilities,
                options_data,
                effective,
                codex_unsupported,
            )
            if not reason:
                reason = evaluate(
                    c,
                    effective,
                    self.cfg,
                    item,
                    item.get("insights", {}).get(model, {}),
                    options_data,
                    self.inputs + reserve,
                    out,
                    context.assessment,
                    eligibility.registered.get(name),
                    context.financial,
                    (
                        context.protocol_for(name, model, options_data)
                        if context.protocol_for
                        else None
                    ),
                    replay=context.replay is not None,
                )
            if reason:
                c.reason = reason
                c.status = "excluded"


def rank(
    alias: Alias,
    cfg: Settings,
    catalogs: Mapping[str, set[str] | None],
    details: dict[str, dict[str, Any]],
    data: dict[str, Any],
    inputs: int,
    outputs: int,
    *,
    context: RankingContext = RankingContext(),
) -> list[Candidate]:
    rows: list[Candidate] = []
    leaves = alias_graph.leaves(cfg, alias, context.alias_name)
    codex_error = _codex_error(leaves, cfg, catalogs, data)
    request = _RequestOptions(
        alias.validate_output or alias.structured_output == "require"
    )
    eligibility = _Eligibility(
        catalogs,
        context.registered or {},
        context.disabled or {},
        (
            set(context.policy.models)
            if context.policy and context.policy.models is not None
            else None
        ),
        context.attempted,
        context.next_step,
    )
    ranking = _Ranking(
        alias,
        cfg,
        details,
        data,
        inputs,
        outputs,
        context,
        eligibility,
        request,
        codex_error,
    )
    for leaf in leaves:
        ranking.add_leaf(leaf, rows)
    if context.replay:
        return rows
    ordered = order(alias, cfg, rows, context.assessment, context.capacity)
    if ordered and ordered[0].status == "eligible":
        ordered[0].status = "selected"
    return ordered


def order(
    alias: Alias,
    cfg: Settings,
    rows: list[Candidate],
    assessment: Assessment | None,
    capacity: Callable[[str], int] | None,
    depth: int = 0,
) -> list[Candidate]:
    """A parent orders targets, never individual grandchildren."""
    branches: dict[int, list[Candidate]] = {}
    for c in rows:
        branches.setdefault(c.positions[depth], []).append(c)
    for index, group in branches.items():
        target = alias.targets[index]
        if target.alias:
            branches[index] = order(
                cfg.aliases[target.alias], cfg, group, None, capacity, depth + 1
            )
        elif target.catalog and alias.strategy in ROTATING | SEQUENTIAL:
            score(alias, group, assessment, capacity)
    if alias.strategy in ROTATING | SEQUENTIAL:
        result = _ordered_targets(alias, branches)
    else:
        result = _ranked_targets(alias, branches, assessment, capacity, depth)
    return sorted(result, key=lambda row: row.status == "excluded")


def _ordered_targets(
    alias: Alias, branches: dict[int, list[Candidate]]
) -> list[Candidate]:
    result = []
    for index, group in branches.items():
        for row in group:
            if row.status == "eligible" and not row.reason:
                row.reason = {
                    "direct": "Direct target",
                    "failover": "Primary" if not index else f"Fallback {index}",
                    "round_robin": "Round-robin",
                    "weighted_round_robin": f"Weight {alias.targets[index].weight}",
                }.get(alias.strategy, "Controlled rollout")
            result.append(row)
    return result


def _propagate_branch_status(head: Candidate, group: list[Candidate]) -> None:
    if head.performance_fallback:
        # Rotation within this branch can select another child.
        for item in group[1:]:
            item.performance_fallback = True
    if head.status == "excluded" and len(group) > 1:
        for item in group[1:]:
            if item.status == "eligible":
                item.status = "excluded"
                item.reason = head.reason


def _ranked_targets(
    alias: Alias,
    branches: dict[int, list[Candidate]],
    assessment: Assessment | None,
    capacity: Callable[[str], int] | None,
    depth: int,
) -> list[Candidate]:
    # Rank all directly offered models together. A nested alias competes
    # as one branch so its own ordering and weights remain intact.
    heads = [
        row
        for i, group in branches.items()
        for row in (group[:1] if alias.targets[i].alias else group)
    ]
    score(alias, heads, assessment, capacity)
    result = []
    for head in heads:
        index = head.positions[depth]
        if not alias.targets[index].alias:
            result.append(head)
            continue
        group = branches[index]
        _propagate_branch_status(head, group)
        result.extend(group)
    return result


def _apply_metric_requirement(alias: Alias, rows: list[Candidate]) -> bool:
    required = METRIC.get(alias.strategy)
    use_fallback = bool(alias.fallback_model) and not any(
        c.status == "eligible" and required in c.metrics for c in rows
    )
    for c in rows:
        if c.status == "eligible" and required and required not in c.metrics:
            if use_fallback and c.model == alias.fallback_model:
                c.performance_fallback = True
                c.reason = f"Fallback · no eligible model has 24h {required} data"
            else:
                c.status = "excluded"
                c.reason = required.capitalize() + " unknown or stale"
    return use_fallback


def _metric_bounds(
    valid: list[Candidate], weights: Mapping[str, float]
) -> dict[str, tuple[float, float]]:
    bounds = {}
    for k in weights:
        values = [c.metrics[k] for c in valid if k in c.metrics]
        if values:
            bounds[k] = (min(values), max(values))
    return bounds


def _metric_ratio(key: str, value: float, bounds: tuple[float, float]) -> float:
    low, high = bounds
    if high == low:
        return 1
    ratio = (value - low) / (high - low)
    return 1 - ratio if key in ("cost", "latency") else ratio


def _score_metrics(valid: list[Candidate], weights: Mapping[str, float]) -> None:
    bounds = _metric_bounds(valid, weights)
    for c in valid:
        score = 0.0
        for k, weight in weights.items():
            if k not in c.metrics:
                continue
            score += weight * _metric_ratio(k, c.metrics[k], bounds[k])
        c.score = round(score, 8)
        missing = [k for k, w in weights.items() if w and k not in c.metrics]
        c.reason = "Missing " + ", ".join(missing) if missing else "Meets limits"


def _ranking_weights(
    alias: Alias, assessment: Assessment | None
) -> Mapping[str, float]:
    if alias.weights:
        weights = alias.weights.model_dump()
    else:
        weights = (
            {METRIC[alias.strategy]: 100} if alias.strategy in METRIC else BALANCED
        )
    if assessment:
        weights = assessment.weights.model_dump()
    return weights


def score(
    alias: Alias,
    rows: list[Candidate],
    assessment: Assessment | None,
    capacity: Callable[[str], int] | None,
) -> None:
    use_fallback = _apply_metric_requirement(alias, rows)
    weights = _ranking_weights(alias, assessment)
    valid = [c for c in rows if c.status == "eligible"]
    if not use_fallback:
        _score_metrics(valid, weights)
    routine = assessment and assessment.task == "routine"
    preferred = alias.routine_tiebreak if routine else None

    def priority(c: Candidate) -> tuple[bool, bool, float, float, float]:
        return (
            c.status == "excluded",
            alias.prefer_subscriptions and not c.subscription,
            -(c.score or 0),
            -c.metrics.get("capability_match", 0),
            -sum(w for k, w in weights.items() if k in c.metrics),
        )

    rows.sort(
        key=lambda c: (
            priority(c),
            c.model != preferred,
            capacity(c.connection) if capacity else 0,
            c.target,
            c.connection,
            c.model,
        )
    )
    if valid and routine:
        winner = rows[0]
        tied = {c.model for c in valid if priority(c) == priority(winner)}
        if len(tied) > 1:
            rule = (
                "Your routine preference"
                if winner.model == preferred
                else "Alphabetical target, connection and model order"
            )
            winner.reason = (
                f"{len(tied)} models tied. {rule} broke the tie. {winner.reason}"
            )


def reports(pool: Pool | None) -> dict[str, dict[str, Any]]:
    return (
        {a.name: a.usage_report.model_dump() for a in pool.accounts if a.usage_report}
        if pool
        else {}
    )


def _text_messages(data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    reserve = 0
    messages = []
    for m in data["messages"]:
        content = m["content"]
        if isinstance(content, list):
            text = []
            for part in content:
                if part["type"] == "text":
                    text.append(part["text"])
                else:
                    reserve += 4096
            content = "\n".join(text)
        messages.append({**m, "content": content})
    data = {**data, "messages": messages}
    return data, reserve


def input_estimate(data: dict[str, Any]) -> int:
    # Base64 is a transport encoding. Never count it as prompt text or quote
    # text-only prices for media. Leave room for each provider's media tokens.
    reserve = searxng.RESERVE if searxng.requested(data) else 0
    if "_rerank" in data:
        # Cross-encoders evaluate the query once per document.
        reserve += (len(data["messages"]) - 2) * len(
            data["messages"][0]["content"].encode()
        )
    if "mask" in data.get("image", {}):
        data = {
            **data,
            "image": {k: v for k, v in data["image"].items() if k != "mask"},
        }
        reserve += 4096
    if any(isinstance(m["content"], list) for m in data["messages"]):
        data, media_reserve = _text_messages(data)
        reserve += media_reserve
    return (
        reserve
        + len(json.dumps(data, ensure_ascii=False).encode())
        + 16 * len(data["messages"])
        + 32
    )
