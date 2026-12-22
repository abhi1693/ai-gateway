"""Shared 24 kHz mono PCM16 delivery for speech and chat audio."""

import base64
import io
import wave


def pcm_wav(parts):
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
