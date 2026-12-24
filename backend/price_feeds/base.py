"""Normalize public prices before storing an independent snapshot per feed."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from typing import Any

from .rates import Block, Entry, Part, collect, paired


class Feed(ABC):
    url: str

    def parse(self, body: object) -> dict[str, list[Block]]:
        if not isinstance(body, dict):
            raise TypeError("Expected a pricing feed object")
        return collect(self.entries(body))

    @abstractmethod
    def entries(self, body: dict[str, Any]) -> Iterator[Entry]:
        """Yield provider, exact model ID and rate blocks."""


class PairedFeed(Feed):
    def entries(self, body: dict[str, Any]) -> Iterator[Entry]:
        return paired(self.parts(body))

    @abstractmethod
    def parts(self, body: dict[str, Any]) -> Iterator[Part]:
        """Yield entries with a context threshold and high-side flag."""
