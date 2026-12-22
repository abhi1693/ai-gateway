from typing import ClassVar

from settings import FEATURE_DEFAULTS

from .base import Model
from .capabilities import Capabilities
from .media import MediaWorkflow


class CodexModel(Model):
    protocols: ClassVar[dict[str, str]] = {"chat": "codex"}

    def account_capabilities(self, account):
        return Capabilities(
            efforts=account.efforts.get(self.id) if account else None,
            inputs=account.input_modes.get(self.id, ("text", "image"))
            if account
            else ("text", "image"),
            outputs=("text", "image"),
        )

    def inventory_capabilities(self, info):
        inputs = ("text", "image") if info.get("input_image", True) else ("text",)
        return Capabilities(inputs=inputs, outputs=("text", "image"))

    def inventory_modes(self, info, inputs, outputs):
        return list(self.inventory_capabilities(info).inputs), ["text"]

    def media_paths(self, facts):
        caps = self.account_capabilities(None)
        return [
            MediaWorkflow(
                operation="image",
                method="codex",
                image=caps.image_profile(FEATURE_DEFAULTS.model_dump()),
            )
        ]
