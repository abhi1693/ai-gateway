from dataclasses import dataclass
from typing import ClassVar, Literal

from models import Model
from models.cerebras import CerebrasModel

from .base import Definition


@dataclass(frozen=True)
class Cerebras(Definition):
    id: str = "cerebras"
    name: str = "Cerebras"
    url: str = "https://api.cerebras.ai/v1"
    token_field: Literal["max_completion_tokens"] = "max_completion_tokens"
    embeddings: ClassVar[bool] = False
    model_type: ClassVar[type[Model]] = CerebrasModel
