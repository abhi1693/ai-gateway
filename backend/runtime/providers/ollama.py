from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class Ollama(Definition):
    id: str = "ollama"
    name: str = "Ollama"
    url: str = "http://ollama:11434/v1"
    local: bool = True
