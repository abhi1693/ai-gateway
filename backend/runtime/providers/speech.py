"""Speech discovery and OpenAI-compatible transport defaults."""

from typing import ClassVar

from models.capabilities import Capabilities


class SpeechAdapter:
    speech_prefixes: ClassVar[tuple[str, ...]] = ()
    speech_formats: ClassVar[tuple[str, ...]] = ("mp3", "wav")
    speech_options: ClassVar[tuple[str, ...]] = ()
    speech_protocols: ClassVar[tuple[str, ...]] = ("speech",)

    def preset_voices(self, model):
        return ()

    def dedicated_speech(self, provider):
        return False

    def is_speech(self, row):
        modes = row.get("output_modalities")
        if isinstance(modes, list) and any(
            v == "speech" or (isinstance(v, dict) and v.get("type") == "speech")
            for v in modes
        ):
            return True
        endpoints = row.get("supported_endpoints")
        caps = row.get("capabilities")
        return (
            row["id"].startswith(self.speech_prefixes)
            or isinstance(endpoints, list)
            and any(
                isinstance(v, str) and v.rstrip("/").endswith("/audio/speech")
                for v in endpoints
            )
            or isinstance(caps, dict)
            and any(caps.get(k) is True for k in ("speech", "tts", "text_to_speech"))
            or any(
                str(row.get(k, "")).lower()
                in ("speech", "tts", "text-to-speech", "text_to_speech")
                for k in ("type", "task", "kind", "pipeline_tag")
            )
        )

    def voice_ids(self, row, mode, params):
        voice = params.get("voice") if isinstance(params, dict) else None
        values = (
            voice.get("values", voice.get("enum")) if isinstance(voice, dict) else None
        )
        if not isinstance(values, list):
            values = mode.get("voices", row.get("voices"))
        voices = {}
        if isinstance(values, list):
            for value in values:
                if isinstance(value, dict):
                    value = (
                        value.get("id") or value.get("voice_id") or value.get("name")
                    )
                if (
                    isinstance(value, str)
                    and value.strip()
                    and value.isprintable()
                    and len(value) <= 256
                ):
                    voices[value] = None
                    if len(voices) == 256:
                        break
        return tuple(voices) or self.preset_voices(row["id"])

    def speech_capabilities(self, row):
        modes = row.get("output_modalities") or ()
        mode = next(
            (m for m in modes if isinstance(m, dict) and m.get("type") == "speech"), {}
        )
        params = mode.get("supported_parameters", row.get("supported_parameters"))
        field = params.get("response_format") if isinstance(params, dict) else None
        formats = (
            field.get("values")
            if isinstance(field, dict)
            else row.get("response_formats")
        )
        options = self.speech_options
        speed_range = (0.25, 4.0)
        if isinstance(params, dict):
            options = tuple(k for k in ("speed", "instructions") if k in params)
            speed = params.get("speed")
            if isinstance(speed, dict):
                lo, hi = speed.get("min"), speed.get("max")
                if (
                    type(lo) in (int, float)
                    and type(hi) in (int, float)
                    and 0 < lo <= hi
                ):
                    speed_range = (max(lo, 0.25), min(hi, 4.0))
        return Capabilities(
            protocol="speech",
            inputs=("text",),
            outputs=("audio",),
            streaming=False,
            usage=False,
            speech_formats=tuple(
                f
                for f in self.speech_formats
                if not isinstance(formats, list) or f in formats
            ),
            speech_options=options,
            speech_voices=self.voice_ids(row, mode, params),
            speech_speed=speed_range,
        )

    def speech_headers(self, provider, headers):
        return headers

    async def speech_audio(self, raw, mime, fmt, meter):
        allowed = (
            ("audio/mpeg", "audio/mp3")
            if fmt == "mp3"
            else ("audio/wav", "audio/x-wav", "audio/wave")
        )
        if mime not in (*allowed, "application/octet-stream"):
            raise ValueError
        return raw

    def speech_request(self, provider, body):
        return provider.base_url.rstrip("/") + "/audio/speech", body
