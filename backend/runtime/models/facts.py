"""Normalize public model facts before using them as discovery hints."""

import math
from decimal import Decimal, InvalidOperation

from .capabilities import Metadata
from .capabilities import modalities as advertised_modes


def number(value: object, multiplier: int = 1) -> float | None:
    if type(value) not in (str, int, float) or len(str(value)) > 48:
        return None
    try:
        n = Decimal(str(value))
        exponent = n.as_tuple().exponent
        if isinstance(exponent, int) and 0 <= n <= 10**12 and exponent >= -30:
            return float(n * multiplier)
    except InvalidOperation:
        pass
    return None


def clean(data: Metadata) -> dict[str, object]:
    return {
        k: v
        for k, v in data.items()
        if v is not None
        and (
            type(v) is bool
            or ((type(v) is float or type(v) is int) and math.isfinite(v))
        )
    }


def modalities(source: object) -> dict[str, object]:
    if not isinstance(source, dict):
        return {}
    return {
        kind + "_" + mode: mode in modes
        for kind in ("input", "output")
        if (modes := advertised_modes(source, kind)) is not None
        for mode in ("text", "image", "audio", "video", "file")
    }


def common_facts(row: Metadata) -> dict[str, object]:
    info = modalities(row)
    for key, fields in {
        "context": (
            "context_length",
            "max_context_length",
            "context_window",
            "max_model_len",
            "contextWindow",
        ),
        "output": ("max_completion_tokens", "max_output_tokens", "maxOutputTokens"),
    }.items():
        for field in fields:
            value = row.get(field)
            if type(value) is int and 0 < value <= 10**10:
                info[key] = value
                break
    caps = row.get("capabilities")
    if isinstance(caps, dict):
        for k in ("streaming", "web_search", "structured_outputs", "reasoning"):
            if type(caps.get(k)) is bool:
                info[k] = caps[k]
    return clean(info)
