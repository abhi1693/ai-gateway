from dataclasses import dataclass
from typing import ClassVar

from .base import Definition


@dataclass(frozen=True)
class DeepSeek(Definition):
    responses_api: ClassVar[bool] = True
    id: str = "deepseek"
    name: str = "DeepSeek"
    url: str = "https://api.deepseek.com"
