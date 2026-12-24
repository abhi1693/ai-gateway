"""Claude Developer API with native Messages and model discovery."""

from dataclasses import dataclass
from typing import ClassVar

from config.settings import ANTHROPIC_BASE
from models import Model
from models.claude import Claude

from .base import Definition
from .transport import Payload


@dataclass(frozen=True)
class Anthropic(Definition):
    id: str = "anthropic"
    name: str = "Anthropic (Claude)"
    url: str = ANTHROPIC_BASE
    model_type: ClassVar[type[Model]] = Claude
    embeddings: ClassVar[bool] = False
    cursor_param: ClassVar[str] = "after_id"
    catalog_headers: ClassVar = {"anthropic-version": "2026-10-21"}

    def supports_chat(self, row: Payload) -> bool:
        return row.get("lifecycle") != "retired" and super().supports_chat(row)
