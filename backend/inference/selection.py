"""Rank alias candidates for previews and live requests without sharing attempt state."""

import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

from catalog_sync import discovery
from completion_pipeline import counting
from concurrency.async_work import compute
from config.settings import Alias, DecisionModel, Project, Settings
from costs import auxiliary, ledger
from costs import messages as cost_messages
from costs.messages import Blocked
from costs.models import CostBudget, CostPeriod
from fastapi import HTTPException
from identity.token_policy import Meter, Policy
from inference import circuits, execution, policies, routing
from inference.eligibility import CandidateChecks
from inference.execution import Execution
from inference.intent import Assessment
from inference.provider_catalog import Details, ProviderCatalog
from inference.routing import Candidate

if TYPE_CHECKING:
    from inference.completions import Admission

type Rules = list[tuple[CostBudget, CostPeriod]]
type Classifier = Callable[
    [Settings, DecisionModel, str, Execution], Awaitable[Assessment]
]


async def rank_candidates(
    run: Execution,
    rank: Callable[[Details, Rules, Assessment | None], Awaitable[list[Candidate]]],
    refresh: Callable[[], Awaitable[tuple[Details, Rules]]],
    *,
    classify: Callable[[], Awaitable[Assessment]] | None,
) -> tuple[list[Candidate], Details]:
    """Only classify after a viable first pass. Previews never supply a classifier."""
    details, rules = await refresh()
    rows = await rank(details, rules, None)
    if classify is None or not rows or rows[0].status != "selected":
        return rows, details
    first_decision = run.assessment is None
    assessment = await classify()
    if error := run.budget_error(calls_needed=run.answer_calls):
        raise HTTPException(429, error)
    if first_decision:
        # Classification or a concurrent cache miss can consume the last quota.
        details, rules = await refresh()
    return await rank(details, rules, assessment), details


def budget_error(denials: list[Blocked]) -> Blocked:
    # Alternatives only need one candidate to become available.
    limited = [b for b in denials if b.reset_at]
    if limited:
        return min(limited, key=lambda b: b.reset_at or 0)
    return cost_messages.Blocked(cost_messages.common(b.cost_reason for b in denials))


@dataclass(slots=True, repr=False)
class _Ranking:
    """One ranking pass and its optional refresh after classification."""

    catalog: ProviderCatalog
    policy: Policy | None
    meter: Meter
    admission: "Admission"
    data: dict[str, Any]
    run: Execution
    project: Project
    sources: discovery.AliasSources
    preview: bool
    dimensions: Sequence[tuple[int, int]]
    denials: list[Blocked] = field(default_factory=list)
    cooling: dict[tuple[str, str], int] = field(default_factory=dict)

    async def ranked(
        self, details: Details, rules: Rules, assessment: Assessment | None
    ) -> list[Candidate]:
        sources, run = self.sources, self.run
        # Take snapshots on the loop before scoring. Admission still
        # rechecks the winning connection after the asynchronous work.
        active = {
            name: (
                sources.accounts[name].active
                if name in sources.accounts
                else self.admission.providers[name]
            )
            for name in sources.names
        }
        limits = {name: a.limits for name, a in sources.accounts.items()}
        self.cooling = {} if run.batch else circuits.cooling(self.catalog.cfg, details)
        rank_start = time.monotonic()
        self.denials.clear()
        checks = CandidateChecks(
            cfg=self.catalog.cfg,
            active=active,
            limits=limits,
            cooling=self.cooling,
            max_tokens=self.project.max_tokens,
            dimensions=self.dimensions,
            budgeted=bool(self.policy and self.policy.budget),
            failed_targets=run.failed_targets,
            native=run.native,
            has_schema=bool(run.entry_schemas),
            support_for=self.catalog.support_for,
            batch_supported=self.catalog.batch_supported if run.batch else None,
        )
        result = await compute(self.score, assessment, checks, details, rules)
        run.phase("ranking", rank_start)
        return result

    def _can_count(self, choice: Candidate) -> bool:
        if self.preview or self.run.batch:
            return False
        support = self.catalog.support_for(choice.connection, choice.model)
        return counting.supported(
            self.catalog.cfg.providers.get(choice.connection),
            support.for_request(self.data).protocol,
            self.data,
        )

    def _output_limit(self) -> int:
        if self.data.keys() & {"_embedding", "_moderation", "_rerank"}:
            return 0
        limit: int = self.data.get(
            "max_tokens",
            self.data.get("max_completion_tokens", self.project.max_tokens),
        )
        return limit

    def score(
        self,
        assessment: Assessment | None,
        checks: CandidateChecks,
        details: Details,
        rules: Rules,
    ) -> list[Candidate]:
        run, sources, catalog = self.run, self.sources, self.catalog
        alias, additional = auxiliary.answer_budget(
            run,
            cfg=catalog.cfg,
            decision=sources.decision if assessment is None else None,
            prompt=sources.prompt or "",
            registered=catalog.registered,
            rules=rules,
            quote_for=partial(catalog.quote_for, project=self.project, details=details),
        )
        financial = ledger.candidate_filter(
            rules,
            self.meter,
            catalog.registered,
            run.report["requested"],
            additional,
            self.denials,
            can_count=self._can_count,
        )
        return routing.rank(
            alias,
            catalog.cfg,
            sources.catalogs,
            details,
            self.data,
            run.input_tokens,
            self._output_limit(),
            context=routing.RankingContext(
                assessment=assessment,
                search_provider=run.search_provider,
                capabilities=checks.blocked,
                registered=catalog.registered,
                protocol_for=lambda n, m, d: (
                    "openai_batch"
                    if run.batch
                    else catalog.support_for(n, m).for_request(d).protocol
                ),
                financial=financial,
                next_step=run.next_step,
                attempted=run.attempted,
                project=self.project,
                alias_name=run.report["requested"],
                capacity=lambda name: checks.active.get(name, 0),
                policy=self.policy,
                disabled=catalog.disabled,
            ),
        )

    async def selected(
        self, alias: Alias, classify: Callable[[], Awaitable[Assessment]] | None
    ) -> tuple[list[Candidate], Details] | None:
        sources, run = self.sources, self.run
        metadata_names = (
            list(sources.catalogs)
            if alias.max_cost_usd is not None or self.meter.enforced
            else sources.names
        )
        refresh = partial(
            self.catalog.snapshots.for_ranking,
            run,
            self.meter,
            metadata_names,
            sources.accounts,
            self.catalog.pool,
        )
        rows, details = await rank_candidates(
            run, self.ranked, refresh, classify=classify
        )
        if rows and rows[0].status == "selected":
            return rows, details
        if self.denials:
            raise budget_error(self.denials)
        if not run.attempted:
            routing.check_exclusions(
                rows,
                self.cooling,
                details,
                sources.accounts,
                alias.quota_reserve_pct,
                catalogs=(sources.catalogs[n] for n in sources.names),
            )
        return None


@dataclass(frozen=True, slots=True, repr=False)
class AliasSelector:
    catalog: ProviderCatalog
    decision_cache: execution.DecisionCache

    async def _ranking(
        self,
        policy: Policy | None,
        meter: Meter,
        admission: "Admission",
        data: dict[str, Any],
        run: Execution,
        dimensions: Sequence[tuple[int, int]],
        *,
        preview: bool,
    ) -> _Ranking | None:
        resolve = partial(self.catalog.lookup, purpose=policies.specialist(data))
        sources = await discovery.alias_sources(
            self.catalog.cfg, run, resolve, self.catalog.pool, preview=preview
        )
        if sources is None:
            return None
        return _Ranking(
            self.catalog,
            policy,
            meter,
            admission,
            data,
            run,
            execution.require_project(run.project),
            sources,
            preview,
            dimensions,
        )

    async def preview(
        self,
        policy: Policy | None,
        admission: "Admission",
        data: dict[str, Any],
        run: Execution,
        *,
        dimensions: Sequence[tuple[int, int]],
    ) -> list[Candidate] | None:
        ranking = await self._ranking(
            policy, run.meter, admission, data, run, dimensions, preview=True
        )
        if ranking is None:
            return None
        selected = await ranking.selected(execution.require_alias(run.alias), None)
        return selected[0] if selected else None

    async def choose(
        self,
        policy: Policy | None,
        meter: Meter,
        admission: "Admission",
        data: dict[str, Any],
        assess: Classifier | None,
        run: Execution,
        *,
        dimensions: Sequence[tuple[int, int]],
    ) -> Candidate | None:
        ranking = await self._ranking(
            policy, meter, admission, data, run, dimensions, preview=False
        )
        if ranking is None:
            return None
        alias = execution.require_alias(run.alias)
        classify = None
        if alias.decision:
            if assess is None:
                raise HTTPException(503, "decision_model_unavailable")
            classify = partial(
                run.assess,
                self.decision_cache,
                assess,
                self.catalog.cfg,
                ranking.sources.prompt,
            )
        selected = await ranking.selected(alias, classify)
        if selected is None:
            return None
        rows, details = selected
        return await routing.select_candidate(
            run, meter, alias, self.catalog.cfg, rows, details
        )
