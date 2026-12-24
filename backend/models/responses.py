from typing import ClassVar

from .base import Model
from .capabilities import Capabilities, Metadata


class ResponsesModel(Model):
    protocols: ClassVar[dict[str, str]] = {"chat": "responses"}

    def capabilities(
        self, row: Metadata, *, video_enabled: bool = False
    ) -> Capabilities:
        caps = super().capabilities(row)
        return Capabilities(
            protocol="responses",
            efforts=caps.efforts,
            inputs=tuple(
                mode
                for mode in ("text", "image")
                if caps.inputs is None or mode in caps.inputs
            ),
            outputs=("text",),
        )
