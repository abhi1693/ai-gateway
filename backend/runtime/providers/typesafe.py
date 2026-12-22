from dataclasses import dataclass

from .base import Definition, model_id


@dataclass(frozen=True)
class TypeSafe(Definition):
    id: str = "typesafe"
    name: str = "TypeSafe"
    url: str = "https://api.typesafe.ai/v1"

    decision_only = True

    def model_facts(self, row):
        return {**super().model_facts(row), "streaming": False}

    def supports_operation(self, channel, model, operation, protocols):
        return (
            channel != "subscription"
            and operation == "decision"
            and "systemone" in protocols
        )

    def parse_page(self, data, provider, discovered, facts):
        rows = data["models"]
        if not isinstance(rows, list):
            raise TypeError
        if facts is not None:
            facts.update({model_id(row["name"]): {"streaming": False} for row in rows})
        return {"data": [{"id": row["name"]} for row in rows]}
