"""Claude Developer API with OpenAI-compatible chat and native model discovery."""

from dataclasses import dataclass
from typing import ClassVar

from models.claude import Claude

from .base import Definition


@dataclass(frozen=True)
class Anthropic(Definition):
    id: str = "anthropic"
    name: str = "Anthropic (Claude)"
    url: str = "https://api.anthropic.com/v1"
    model_type = Claude
    cursor_param = "after_id"
    catalog_headers: ClassVar = {"anthropic-version": "2026-10-21"}

    def supports_chat(self, row):
        return row.get("lifecycle") != "retired" and super().supports_chat(row)
