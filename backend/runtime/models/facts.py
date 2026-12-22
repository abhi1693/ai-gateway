"""Normalize public model facts before using them as discovery hints."""

import math
from decimal import Decimal, InvalidOperation

from .capabilities import modalities as advertised_modes


def number(value, multiplier=1):
    if type(value) not in (str, int, float) or len(str(value)) > 48:
        return None
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 <= n <= 10**12 and n.as_tuple().exponent >= -30:
            return float(n * multiplier)
    except InvalidOperation:
        pass
    return None


def clean(data):
    return {
        k: v
        for k, v in data.items()
        if v is not None
        and (type(v) is bool or (type(v) in (float, int) and math.isfinite(v)))
    }


def modalities(source):
    if not isinstance(source, dict):
        return {}
    return {
        kind + "_" + mode: mode in modes
        for kind in ("input", "output")
        if (modes := advertised_modes(source, kind)) is not None
        for mode in ("text", "image", "audio", "video", "file")
    }


def common_facts(row):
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
            if type(row.get(field)) is int and 0 < row[field] <= 10**10:
                info[key] = row[field]
                break
    caps = row.get("capabilities")
    if isinstance(caps, dict):
        for k in ("streaming", "web_search", "structured_outputs", "reasoning"):
            if type(caps.get(k)) is bool:
                info[k] = caps[k]
    return clean(info)
