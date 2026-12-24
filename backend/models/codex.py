from typing import TYPE_CHECKING, ClassVar

from config.settings import FEATURE_DEFAULTS

from .base import Model
from .capabilities import Capabilities, Metadata
from .media import MediaWorkflow

if TYPE_CHECKING:
    from inference.pool import Account
    from model_registry.schema import Facts


class CodexModel(Model):
    protocols: ClassVar[dict[str, str]] = {"chat": "codex"}

    def account_capabilities(self, account: "Account | None") -> Capabilities:
        return Capabilities(
            efforts=account.efforts.get(self.id) if account else None,
            inputs=(
                account.input_modes.get(self.id, ("text", "image"))
                if account
                else ("text", "image")
            ),
            outputs=("text", "image"),
        )

    def inventory_capabilities(self, info: Metadata) -> Capabilities:
        inputs = ("text", "image") if info.get("input_image", True) else ("text",)
        return Capabilities(inputs=inputs, outputs=("text", "image"))

    def inventory_modes(
        self, info: Metadata, inputs: list[str] | None, outputs: list[str] | None
    ) -> tuple[list[str] | None, list[str] | None]:
        return list(self.inventory_capabilities(info).inputs or ()), ["text"]

    def media_paths(self, facts: "Facts") -> list[MediaWorkflow]:
        caps = self.account_capabilities(None)
        return [
            MediaWorkflow(
                operation="image",
                method="codex",
                image=caps.image_profile(FEATURE_DEFAULTS.model_dump()),
            )
        ]
