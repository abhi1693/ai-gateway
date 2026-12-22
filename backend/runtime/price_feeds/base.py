"""Normalize public prices before storing an independent snapshot per feed."""

from abc import ABC, abstractmethod

from .rates import collect, paired


class Feed(ABC):
    url: str

    def parse(self, body):
        return collect(self.entries(body))

    @abstractmethod
    def entries(self, body):
        """Yield provider, exact model ID and rate blocks."""


class PairedFeed(Feed):
    def entries(self, body):
        return paired(self.parts(body))

    @abstractmethod
    def parts(self, body):
        """Yield entries with a context threshold and high-side flag."""
