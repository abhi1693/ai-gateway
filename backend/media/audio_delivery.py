"""Shared 24 kHz mono PCM16 delivery for speech and chat audio."""

import base64
import io
import wave
from collections.abc import Sequence


def pcm_wav(parts: Sequence[str]) -> bytes:
    # Providers split either the encoded string or individually encoded frames.
    try:
        raw = base64.b64decode("".join(parts), validate=True)
    except ValueError:
        raw = b"".join(base64.b64decode(p, validate=True) for p in parts)
    if not raw or len(raw) % 2:
        raise ValueError
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(raw)
    return out.getvalue()


def finalize_wav(raw: bytes) -> bytes:
    """Resolve streaming RIFF lengths only when both sizes are unknown."""
    unknown = b"\xff" * 4
    if raw[:12] != b"RIFF" + unknown + b"WAVE":
        return raw
    offset = 12
    alignment = None
    while offset + 8 <= len(raw):
        kind = raw[offset : offset + 4]
        length = raw[offset + 4 : offset + 8]
        start = offset + 8
        size = int.from_bytes(length, "little")
        if kind == b"data":
            remaining = len(raw) - start
            if alignment is None or alignment <= 0:
                raise ValueError
            if length != unknown or not remaining or remaining % alignment:
                raise ValueError
            return b"".join(
                (
                    raw[:4],
                    (len(raw) - 8).to_bytes(4, "little"),
                    raw[8 : offset + 4],
                    remaining.to_bytes(4, "little"),
                    raw[start:],
                )
            )
        if kind == b"fmt " and size >= 16:
            alignment = int.from_bytes(raw[start + 12 : start + 14], "little")
        offset = start + size + (size % 2)
    raise ValueError
