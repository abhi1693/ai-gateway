"""Discovery for the native classifications endpoint, independent of chat guard models."""

from typing import ClassVar

from .transport import Payload


class ModerationAdapter:
    moderation_prefixes: ClassVar[tuple[str, ...]] = ()

    def moderation_inputs(self, row: Payload) -> tuple[str, ...]:
        if not isinstance(row["id"], str):
            raise TypeError
        paths = row.get("supported_endpoints")
        caps = row.get("capabilities")
        if not (
            row["id"].startswith(self.moderation_prefixes)
            or row.get("type") == "moderation"
            or (isinstance(caps, dict) and caps.get("moderation") is True)
            or (
                isinstance(paths, list)
                and any(
                    isinstance(path, str)
                    and path.rstrip("/").endswith("/moderations")
                    and not path.rstrip("/").endswith("/chat/moderations")
                    for path in paths
                )
            )
        ):
            return ()
        inputs = row.get("input_modalities")
        return (
            ("text", "image")
            if isinstance(inputs, list) and "image" in inputs
            else ("text",)
        )
