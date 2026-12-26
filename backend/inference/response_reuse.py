"""Revalidate a cached response without selecting a new route or consuming rotation."""

import copy
from contextlib import AsyncExitStack
from dataclasses import dataclass
from functools import partial
from typing import Any

from caching import keys as cache_keys
from caching.policy import Effective
from concurrency.async_work import compute
from config.settings import Alias, Project
from fastapi import HTTPException, Response
from identity.token_policy import Policy
from inference import routing
from inference.execution import Execution
from inference.provider_catalog import ProviderCatalog
from inference.routing import Candidate
from protocols.chat_protocol import denied_feature
from providers import Capabilities


@dataclass(frozen=True, slots=True, repr=False)
class ResponseReuse:
    catalog: ProviderCatalog

    def cache_destination(
        self,
        choice: Candidate,
        data: dict[str, Any],
        *,
        caps: Capabilities | None = None,
    ) -> tuple[str | None, str]:
        name = choice.connection
        binding = self.catalog.registered.get(name)
        if name in self.catalog.cfg.accounts:
            protocol = "codex"
        else:
            if caps is None:
                caps = self.catalog.support_for(name, choice.model).for_request(data)
            protocol = caps.protocol
        return (binding.connection_id if binding else None, protocol)

    async def replay_alias(
        self,
        run: Execution,
        alias: Alias,
        project: Project,
        route: Candidate,
        data: dict[str, Any],
        policy: Policy | None,
        outgoing: dict[str, Any],
    ) -> tuple[Candidate, Execution] | None:
        """Check only the stored path without selecting or rotating a route."""
        name, model = route.connection, route.model
        models = await self.catalog.lookup(name)
        if not models or model not in models:
            return None
        details = await self.catalog.snapshots.get(run.meter, [name], {})
        rows = await compute(
            routing.rank,
            alias,
            self.catalog.cfg,
            {name: models},
            details,
            data,
            run.input_tokens,
            project.max_tokens,
            context=routing.RankingContext(
                replay=route,
                policy=policy,
                disabled=self.catalog.disabled,
                registered=self.catalog.registered,
                alias_name=run.report["requested"],
                project=project,
                search_provider=run.search_provider,
            ),
        )
        if not rows or rows[0].status == "excluded":
            return None
        choice = rows[0]
        candidate = copy.copy(run)
        try:
            await candidate.apply_branch(self.catalog.cfg, alias, choice, outgoing)
        except HTTPException:
            return None
        return choice, candidate

    def _permitted(
        self,
        choice: Candidate,
        candidate: Execution,
        project: Project,
        policy: Policy | None,
        outgoing: dict[str, Any],
        effective: Effective,
    ) -> Capabilities | None:
        name, model = choice.connection, choice.model
        cfg = self.catalog.cfg
        caps = self.catalog.support_for(name, model).for_request(outgoing)
        budget = (policy and policy.budget) or (
            candidate.alias
            and (
                candidate.alias.max_total_tokens or candidate.alias.max_tokens_per_call
            )
        )
        if (
            not effective.response
            or not cache_keys.text_only(outgoing)
            or denied_feature(
                outgoing,
                cfg.features.get(name, self.catalog.default_policy).effective(model),
            )
            or caps.unsupported(outgoing, bool(budget), max_tokens=project.max_tokens)
        ):
            return None
        return caps

    async def validate_replay(
        self,
        run: Execution,
        data: dict[str, Any],
        policy: Policy | None,
        direct: Candidate | None,
        route: Candidate,
        binding: str,
    ) -> tuple[Candidate, Effective] | None:
        name, model = route.connection, route.model
        project = run.project
        if project is None or name not in routing.grants(self.catalog.cfg, project):
            return None
        outgoing = {**data, "model": model}
        if run.alias:
            replay = await self.replay_alias(
                run, run.alias, project, route, data, policy, outgoing
            )
            if replay is None:
                return None
            choice, candidate = replay
        else:
            if not direct or name != direct.connection or model != direct.model:
                return None
            choice, candidate = direct, run
        flow = run.reuse
        if flow is None or flow.key is None:
            return None
        effective = flow.policy_for(self.catalog.cfg, choice.alias_path)
        caps = self._permitted(choice, candidate, project, policy, outgoing, effective)
        if caps is None:
            return None
        expected = await compute(
            cache_keys.binding,
            run,
            flow.key,
            choice,
            self.cache_destination(choice, outgoing, caps=caps),
            effective,
            outgoing,
        )
        if expected != binding:
            return None
        if run.alias:
            # A rejected cache entry must leave the live route unchanged.
            run.alias = candidate.alias
            run.alias_path, run.alias_limits = (
                candidate.alias_path,
                candidate.alias_limits,
            )
        return choice, effective

    async def reuse_response(
        self,
        run: Execution,
        data: dict[str, Any],
        policy: Policy | None,
        stack: AsyncExitStack,
        direct: Candidate | None = None,
    ) -> Response | None:
        if not run.reuse:
            return None
        validate = partial(self.validate_replay, run, data, policy, direct)
        return await run.reuse.lookup(run, data, stack, validate, self.catalog.cfg)
