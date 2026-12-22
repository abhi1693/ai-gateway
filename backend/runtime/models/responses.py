from typing import ClassVar

from .base import Model
from .capabilities import Capabilities


class ResponsesModel(Model):
    protocols: ClassVar[dict[str, str]] = {"chat": "responses"}

    def capabilities(self, row, *, video_enabled=False):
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
