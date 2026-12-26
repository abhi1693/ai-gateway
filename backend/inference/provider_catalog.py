"""Resolve project-authorized provider catalogs, capabilities and cost bounds."""

import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from catalog_sync import discovery
from concurrency.async_work import compute
from config.settings import FeaturePolicy, Project, Settings
from costs import budgets, ledger
from costs.messages import Blocked
from identity.token_policy import Meter, Policy
from inference import routing
from inference.pool import Pool, matches
from model_registry.resolve import Binding
from models.codex import CodexModel
from providers import Capabilities, Definition

from catalog import OperationCatalog

type Details = dict[str, dict[str, Any]]


@dataclass(frozen=True, slots=True, repr=False)
class ProviderCatalog:
    cfg: Settings
    pool: Pool | None
    registered: dict[str, Binding]
    disabled: dict[str, list[str]]
    services: dict[str, Definition]
    decisions: set[str]
    caches: dict[str, OperationCatalog]
    capabilities: dict[str, dict[str, Capabilities]]
    snapshots: routing.Snapshots
    default_policy: FeaturePolicy

    def selection(
        self, project: Project, targets: Sequence[str], decision: bool
    ) -> dict[str, str]:
        # Intersect grants and pins before looking up catalogs.
        sources = [n for n in project.providers if n != "codex"]
        accounts = [
            n
            for n in self.cfg.accounts
            if "codex" in project.providers and matches(n, project.pin)
        ]
        sources.extend(accounts)
        return self.cfg.routing_targets(
            [n for n in sources if (n in self.decisions) == decision], targets
        )

    async def lookup(
        self, source: str, *, purpose: str = "chat", model: str | None = None
    ) -> set[str] | None:
        if source in self.cfg.accounts:
            if purpose in discovery.SPECIALISTS:
                return set()
            return (
                await self.pool.visible_models(source, model=model)
                if self.pool
                else None
            )
        return await self.caches[source].get(purpose=purpose, model=model)

    async def discover(
        self,
        selected: dict[str, str],
        policy: Policy | None,
        *,
        model: str | None = None,
        partial: bool = False,
        purpose: str = "chat",
    ) -> discovery.Catalogs | None:
        catalogs = await discovery.lookup_catalogs(
            selected, lambda n: self.lookup(n, purpose=purpose, model=model)
        )
        available = {selected[n] for n, ids in catalogs.items() if ids is not None}
        if set(selected.values()) - available and not (partial and available):
            return None

        # A direct call needs at most one set lookup per connection, even
        # for providers with thousands of models. Full listings run off-loop.
        if model is not None:
            return self._collect(catalogs, selected, policy, model)
        return await compute(self._collect, catalogs, selected, policy, model)

    def _collect(
        self,
        catalogs: dict[str, set[str] | None],
        selected: dict[str, str],
        policy: Policy | None,
        model: str | None,
    ) -> discovery.Catalogs:
        aliases: discovery.Catalogs = {}
        for source, ids in catalogs.items():
            if not ids:
                continue
            candidates: Sequence[str]
            if model is not None:
                candidates = (model,) if model in ids else ()
            else:
                candidates = sorted(ids)
            for name in candidates:
                if self._visible(source, name, policy):
                    aliases.setdefault(name, {}).setdefault(
                        selected[source], []
                    ).append(source)
        return aliases

    def _visible(self, source: str, name: str, policy: Policy | None) -> bool:
        binding = self.registered.get(source)
        if binding and not binding.compatible(name):
            return False
        if name in self.disabled.get(source, ()):
            return False
        return policy is None or policy.models is None or name in policy.models

    def support_for(self, name: str, model: str) -> Capabilities:
        if name in self.cfg.accounts:
            account = (
                next((a for a in self.pool.accounts if a.name == name), None)
                if self.pool
                else None
            )
            return CodexModel(model).account_capabilities(account)
        caps = self.capabilities[name].get(model, Capabilities())
        ranks = self.caches[name].rerank_catalog
        if ranks and model in (ranks.models or ()):
            caps = replace(caps, rerank=True)
        dedicated = self.caches[name].transcription_catalog
        if dedicated and model in (dedicated.models or ()):
            caps = replace(caps, transcription=True)
        translations = self.caches[name].translation_catalog
        if caps.translation or (translations and model in (translations.models or ())):
            caps = replace(caps, transcription=True)
        if voice := self.caches[name].speech_caps.get(model):
            caps = replace(caps, speech=voice)
        return (
            self.services[name]
            .model(model, provider=self.cfg.providers[name])
            .request_capabilities(caps)
        )

    def batch_supported(self, name: str, model: str, data: dict[str, Any]) -> bool:
        if name not in self.cfg.providers or not self.cfg.providers[name].openai_api:
            return False
        contract = (
            self.registered[name].resolve(model) if name in self.registered else None
        )
        return (
            self.support_for(name, model).protocol != "responses"
            and not (contract and contract.batch is False)
            and "web_search_options" not in data
            and not set(data.get("modalities", ())) - {"text"}
            and all(isinstance(m["content"], str) for m in data["messages"])
        )

    def quote_for(
        self,
        name: str,
        model: str,
        data: dict[str, Any],
        project: Project,
        details: Details,
        *,
        inputs: int | None = None,
        decision: bool = False,
    ) -> tuple[Decimal | None, str | None]:
        item = details[name]
        info = item.get("insights", {}).get(model, {})
        proto = (
            "codex"
            if name in self.cfg.accounts
            else self.support_for(name, model).for_request(data).protocol
        )
        price = ledger.calculator(
            self.registered.get(name),
            model,
            info,
            "decision" if decision else ledger.operation(data),
            data,
            proto,
            time.time(),
        )
        limit = data.get(
            "max_tokens", data.get("max_completion_tokens", project.max_tokens)
        )
        return (
            price.quote(
                inputs if inputs is not None else ledger.input_bound(data),
                limit,
                unbounded=proto == "codex",
            ),
            price.issue,
        )

    async def direct_budget_denial(
        self,
        meter: Meter | None,
        target: str,
        data: dict[str, Any],
        project: Project,
        decision: bool,
    ) -> Blocked | None:
        if not meter or not meter.enforced:
            return None
        rules = await budgets.restrictions(meter)
        if not rules:
            return None
        info = await self.snapshots.get(meter, [target], {}, prices_only=True)
        upper = await compute(ledger.input_bound, data)
        model = data["model"]
        bound, issue = self.quote_for(
            target, model, data, project, info, inputs=upper, decision=decision
        )
        return ledger.check_rules(
            rules, meter, self.registered.get(target), model, None, [], bound, issue
        )
