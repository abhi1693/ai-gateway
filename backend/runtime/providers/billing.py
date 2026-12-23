"""Optional provider support for cumulative usage charges."""

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import ClassVar


class ReportedBilling(ABC):
    charge_basis: ClassVar[str]

    @abstractmethod
    def reported_usd(self, usage: dict, options: dict) -> Decimal | None:
        """Read the cumulative charge and record any external billing flags."""
