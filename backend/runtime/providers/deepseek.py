from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class DeepSeek(Definition):
    responses_api = True
    id: str = "deepseek"
    name: str = "DeepSeek"
    url: str = "https://api.deepseek.com"
