"""Explicit recovery of missing charges from a retained catalog snapshot."""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from fastapi import HTTPException
from model_registry.resolve import Contract, bindings
from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

from .corrections import CorrectionPolicy
from .models import CostCall
from .pricing import Pricing, Receipt, day_at, price_book

if TYPE_CHECKING:
    from .reconcile import Evidence


async def _revision(s: AsyncSession, row: CostCall) -> str:
    # Never substitute the current catalog for an expired snapshot.
    recorded = row.details.get("catalog")
    versions = (
        await (await s.connection()).execute(
            text("""
        SELECT id, published FROM catalogrevision
        WHERE published <= :at AND (CAST(:known AS text) IS NULL OR id = :known)
        ORDER BY published DESC LIMIT 2
        """),
            {"at": row.created, "known": recorded},
        )
    ).all()
    if not versions or (
        len(versions) == 2 and versions[0].published == versions[1].published
    ):
        raise HTTPException(
            409, "No unambiguous catalog snapshot remains for this call."
        )
    return str(versions[0].id)


class HistoricalRates(CorrectionPolicy):
    def __init__(self, contract: Contract) -> None:
        self.contract = contract

    @classmethod
    async def load(
        cls, s: AsyncSession, workspace: db.Workspace, row: CostCall
    ) -> Self:
        log = await s.get(db.RequestLog, row.trace_id)
        if (
            not log
            or log.owner != workspace.id
            or log.data.get("policy_revision") != workspace.revision
            or not row.connection
            or not row.connection_id
            or workspace.connection_ids.get(row.connection) != row.connection_id
        ):
            raise HTTPException(
                409, "Cannot verify the original account and workspace revision."
            )
        snapshot = await _revision(s, row)
        binding = (await bindings(s, workspace, snapshot)).get(row.connection)
        contract = (
            binding.resolve(row.model) if binding and not binding.subscription else None
        )
        if (
            not contract
            or not contract.implemented
            or contract.operation != row.operation
            or row.provider not in ("custom", contract.provider)
            or row.details.get("reported_model") not in (None, row.model)
            or row.offering not in (None, contract.offering_id)
            or contract.reviewed > row.created
        ):
            raise HTTPException(
                409, "No verified catalog match for this account and model."
            )
        return cls(contract)

    def receipt(self, row: CostCall, evidence: Evidence) -> Receipt:
        old = row.details
        if (
            row.state != "unknown"
            or row.usd is not None
            or row.reserved
            or not row.success
            or not old.get("units")
            or old.get("basis") != "Usage × effective rates"
            or old.get("rates")
        ):
            raise HTTPException(
                409,
                "Requires a successful unpriced call with recorded quantities and no existing rates.",
            )
        options = old.get("options", {})
        batch = options.get("tier") == "batch"
        rates = [
            r
            for r in price_book(self.contract, {}, row.created)
            if (r.get("tier") == "batch") == batch
        ]
        price = Pricing(
            row.channel,
            self.contract.provider,
            row.operation,
            rates,
            options,
            day_at(row.created),
        )
        result = price.calculate(old["units"])
        if result.state not in ("estimated", "free") or not result.details.get("lines"):
            raise HTTPException(
                409, "The historical rates do not fully cover this call."
            )
        result.details = {
            **old,
            **result.details,
            "catalog": self.contract.revision,
            "catalog_provider": self.contract.provider,
            "catalog_offering": self.contract.offering_id,
        }
        result.details.pop("reason", None)
        return result
