"""LLM Prices vendor names and paired context suffixes."""

import re
from collections.abc import Iterator
from typing import Any, ClassVar

from .base import PairedFeed
from .rates import Part, amount, rate


class LLMPrices(PairedFeed):
    url = "https://www.llm-prices.com/current-v1.json"
    fields: ClassVar = {
        "input": "input",
        "output": "output",
        "input_cached": "cache_read",
    }
    vendors: ClassVar = {
        "google": "gemini",
        "anthropic": "anthropic",
        "openai": "openai",
        "xai": "xai",
        "mistral": "mistral",
        "deepseek": "deepseek",
        "typesafe": "typesafe",
    }

    def parts(self, body: dict[str, Any]) -> Iterator[Part]:
        for row in body["prices"]:
            if row.get("vendor") not in self.vendors:
                continue
            model = row["id"]
            name = row.get("name", "")
            threshold, high = 0, False
            if match := re.search(r"(?a) (≤|>)([1-9]\d{0,6})k$", name):
                threshold = int(match[2]) * 1000
                high = match[1] == ">"
                if high:
                    suffix = "-" + match[2] + "k"
                    if not model.endswith(suffix):
                        continue
                    model = model.removesuffix(suffix)
            elif any(
                k in name for k in ("≤", ">", "<", "≥", "image tokens", "text tokens")
            ):
                continue
            try:
                rows = [
                    rate(direction, amount(row[key]))
                    for key, direction in self.fields.items()
                    if row.get(key) is not None
                ]
            except ValueError:
                continue
            yield self.vendors[row["vendor"]], model, [{"rates": rows}], threshold, high
