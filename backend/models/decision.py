from typing import ClassVar

from .base import Model
from .capabilities import Metadata


class DecisionModel(Model):
    protocols: ClassVar[dict[str, str]] = {"decision": "systemone"}

    def model_facts(self, row: Metadata) -> dict[str, object]:
        return {**super().model_facts(row), "streaming": False}
