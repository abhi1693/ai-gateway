from dataclasses import dataclass
from typing import ClassVar

from models import Model
from models.decision import DecisionModel

from .base import Definition, model_id


@dataclass(frozen=True)
class TypeSafe(Definition):
    id: str = "typesafe"
    name: str = "TypeSafe"
    url: str = "https://api.typesafe.ai/v1"

    decision_only: ClassVar[bool] = True

    model_type: ClassVar[type[Model]] = DecisionModel

    def parse_page(self, data, provider, discovered, facts):
        rows = data["models"]
        if not isinstance(rows, list):
            raise TypeError
        if facts is not None:
            facts.update({model_id(row["name"]): {"streaming": False} for row in rows})
        return {"data": [{"id": row["name"]} for row in rows]}
