from typing import ClassVar

from .base import Model


class DecisionModel(Model):
    protocols: ClassVar[dict[str, str]] = {"decision": "systemone"}

    def model_facts(self, row):
        return {**super().model_facts(row), "streaming": False}
