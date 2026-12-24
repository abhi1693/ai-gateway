"""Correction policies compute receipts without changing the ledger."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Self

from fastapi import HTTPException
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

from . import totals
from .balances import INCOMPLETE
from .models import CostCall
from .pricing import NON_METERED, Pricing, Receipt, day_at, decimal, price_book
from .rates import private_rates

if TYPE_CHECKING:
    from .reconcile import Evidence


class CorrectionPolicy(ABC):
    def propose(self, row: CostCall, evidence: Evidence, now: int) -> Receipt:
        if row.revision != evidence.revision:
            raise HTTPException(409, "Charge changed. Preview the correction again.")
        if row.created < (now // totals.DAY - totals.RAW_DAYS) * totals.DAY:
            raise HTTPException(409, "This call has passed the correction window.")
        if row.state == "pending" or row.channel in NON_METERED:
            raise HTTPException(409, "Only settled API calls can be reconciled.")
        if evidence.reference and evidence.reference != row.details.get("reference"):
            raise HTTPException(
                409, "Generation reference does not match the recorded call."
            )
        return self.receipt(row, evidence)

    @abstractmethod
    def receipt(self, row: CostCall, evidence: Evidence) -> Receipt:
        """Price an eligible call using the selected evidence."""


class ProviderEvidence(CorrectionPolicy):
    def receipt(self, row: CostCall, evidence: Evidence) -> Receipt:
        # Confirmed no-charge entries omit the amount.
        old = row.details
        charge = decimal(evidence.usd or "0")
        if charge is None:
            raise HTTPException(422, "Provide a valid USD charge.")
        details = {
            k: v for k, v in old.items() if k not in ("reason", "lines", "basis")
        }
        return Receipt(
            "reported" if charge else "free",
            charge,
            {**details, "basis": "Provider evidence", "lines": []},
        )


class PrivateRates(CorrectionPolicy):
    def __init__(self, overrides: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.overrides = overrides

    @classmethod
    async def load(
        cls, session: AsyncSession, workspace: db.Workspace, rows: Sequence[CostCall]
    ) -> Self:
        query = select(db.ModelOverride).where(
            db.ModelOverride.owner == workspace.id,
            col(db.ModelOverride.model).in_({row.model for row in rows}),
        )
        return cls(
            {
                (key, o.model): o.data
                for o in await session.exec(query)
                if (key := workspace.connection_ids.get(o.name))
            }
        )

    def receipt(self, row: CostCall, evidence: Evidence) -> Receipt:
        old = row.details
        if row.state == "reported" or old.get("basis") in (
            "OpenRouter credits",
            "xAI usage",
            "Provider evidence",
        ):
            raise HTTPException(409, "Repricing cannot replace a reported charge.")
        override = (
            self.overrides.get((row.connection_id, row.model))
            if row.connection_id
            else None
        )
        if not override or not old.get("units") or row.reserved:
            raise HTTPException(
                409,
                "Requires private rates, recorded quantities and a settled reservation.",
            )
        price = self._pricing(row, override)
        result = price.calculate(old["units"])
        if result.state in INCOMPLETE or not any(
            line["source"] == "Override" for line in result.details["lines"]
        ):
            raise HTTPException(409, "The private rates do not fully cover this call.")
        result.details = {
            **{k: v for k, v in old.items() if k != "reason"},
            **result.details,
        }
        return result

    @staticmethod
    def _pricing(row: CostCall, override: dict[str, Any]) -> Pricing:
        old = row.details
        replacements = price_book(None, private_rates(override), row.created)
        if old.get("options", {}).get("tier") == "batch":
            replacements = [r for r in replacements if r.get("tier") == "batch"]
        if not replacements:
            raise HTTPException(409, "Set a private rate first.")
        rates = [
            r for r in old.get("rates", []) if r.get("source") != "Override"
        ] + replacements
        return Pricing(
            row.channel,
            row.provider,
            row.operation,
            rates,
            old.get("options", {}),
            day_at(row.created),
        )
