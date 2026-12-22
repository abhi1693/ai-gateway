from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class LMStudio(Definition):
    id: str = "lmstudio"
    name: str = "LM Studio"
    url: str = "http://host.docker.internal:1234/v1"
    local: bool = True
