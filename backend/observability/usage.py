"""Only cumulative integer counters can reach a usage ledger or trace."""

from typing import Any, TypeGuard


def valid_count(value: object) -> TypeGuard[int]:
    return type(value) is int and 0 <= value <= 10**12


class Usage(dict[str, Any]):
    def chat(self) -> dict[str, Any]:
        counts = dict(self)
        for field, alias in (
            ("prompt_tokens", "input_tokens"),
            ("completion_tokens", "output_tokens"),
        ):
            if alias in counts:
                counts.setdefault(field, counts.pop(alias))
        return counts

    def update_detail(
        self, raw: dict[str, Any], field: str, alias: str, name: str
    ) -> None:
        for detail in (raw.get(field), raw.get(alias)):
            count = detail.get(name) if isinstance(detail, dict) else None
            if (
                name == "cache_write_tokens"
                and count is None
                and isinstance(detail, dict)
            ):
                count = detail.get("cache_creation_tokens")
            if valid_count(count):
                counters = self.setdefault(field, {})
                counters[name] = max(count, counters.get(name, 0))

    def update(self, values: Any = None, /, **kwargs: Any) -> None:
        raw = dict(values or {}, **kwargs)
        for name in (
            "prompt_tokens",
            "input_tokens",
            "completion_tokens",
            "output_tokens",
            "total_tokens",
        ):
            v = raw.get(name)
            if valid_count(v):
                self[name] = max(self.get(name, 0), v)
        # A stream can start with chat fields and end with Responses fields.
        # They describe the same cumulative counters, never separate charges.
        for field, alias in (
            ("prompt_tokens", "input_tokens"),
            ("completion_tokens", "output_tokens"),
        ):
            if field in self and alias in self:
                self[field] = self[alias] = max(self[field], self[alias])
        for field, alias, name in (
            ("prompt_tokens_details", "input_tokens_details", "cached_tokens"),
            ("completion_tokens_details", "output_tokens_details", "reasoning_tokens"),
            ("prompt_tokens_details", "input_tokens_details", "cache_write_tokens"),
        ):
            self.update_detail(raw, field, alias, name)
        inputs = self.get("prompt_tokens", self.get("input_tokens"))
        outputs = self.get("completion_tokens", self.get("output_tokens"))
        if inputs is not None and outputs is not None:
            self["total_tokens"] = max(self.get("total_tokens", 0), inputs + outputs)
