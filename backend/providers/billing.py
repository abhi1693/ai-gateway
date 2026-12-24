"""Optional provider support for cumulative usage charges."""

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import ClassVar

from .transport import Payload


class ReportedBilling(ABC):
    charge_basis: ClassVar[str]

    @abstractmethod
    def reported_usd(self, usage: Payload, options: Payload) -> Decimal | None:
        """Read the cumulative charge and record any external billing flags."""
