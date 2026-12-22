from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class VLLM(Definition):
    id: str = "vllm"
    name: str = "vLLM"
    url: str = "http://vllm:8000/v1"
    local: bool = True
