"""Show executable media paths separately from each service's native specification."""

import json
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

from config.settings import FeaturePolicy, Strict
from models import MediaWorkflow
from providers import ImageProfile
from providers.registry import builtin
from storage.database import Workspace

from catalog import visible_names

from .resolve import Contract
from .schema import Operation

if TYPE_CHECKING:
    from .api import PublishedOffering


def media_paths(offer: "PublishedOffering") -> list[MediaWorkflow]:
    """A public listing describes possible paths, never an account grant."""
    service = builtin(offer.provider)
    model = service.listing(offer.upstream_id, offer.channel) if service else None
    return model.media_paths(offer.facts) if model else []


class AccountModel(Strict):
    name: str
    model: str
    checked: int
    enabled: bool
    operations: list[Operation]
    inputs: list[str] | None = None
    outputs: list[str] | None = None
    image: ImageProfile | None = None
    structured: bool | None = None
    reasoning: bool | None = None


def inventory_models(
    raw: str, features: object
) -> Iterator[tuple[str, dict[str, Any], FeaturePolicy]]:
    """Read visible models with their facts and connection-specific policy."""
    inventory = json.loads(raw)
    policy = FeaturePolicy.model_validate(features)
    facts = inventory.get("facts", {})
    for model in visible_names(inventory["models"]):
        yield model, facts.get(model, {}), policy


def inventory_modes(info: Mapping[str, object], direction: str) -> list[str] | None:
    modes = ("text", "image", "audio", "video", "file")
    # A single positive flag (e.g. the hosted video tool) is not a complete
    # list of the base chat modalities. Only narrow it with explicit evidence.
    if all(f"{direction}_{key}" in info for key in modes):
        return [key for key in modes if info[f"{direction}_{key}"]]
    return None


def _permitted_image(
    info: Mapping[str, Any], flags: Mapping[str, bool]
) -> ImageProfile | None:
    if (
        not flags["image_generation"]
        or not info.get("output_image")
        or not info.get("image_profile")
    ):
        return None
    image = ImageProfile.model_validate(info["image_profile"])
    image.image_editing &= flags["image_editing"]
    image.image_references &= flags["image_references"]
    image.image_mask &= image.image_editing and flags["image_mask"]
    image.image_preserve_unmasked &= image.image_mask
    if not image.image_references:
        image.image_max_inputs = int(image.image_editing)
    return image if image.image_min_inputs <= image.image_max_inputs else None


def _account_modes(
    row: Workspace, link: Contract, name: str, model: str, info: Mapping[str, Any]
) -> tuple[list[str] | None, list[str] | None]:
    inputs = inventory_modes(info, "input")
    outputs = inventory_modes(info, "output")
    if link.operation == "chat" and (service := builtin(link.provider)):
        channel = "subscription" if name in row.config["accounts"] else "api"
        if listing := service.listing(model, channel):
            inputs, outputs = listing.inventory_modes(info, inputs, outputs)
    return inputs, outputs


def private_access(
    row: Workspace,
    link: Contract,
    name: str,
    model: str,
    checked: int,
    info: Mapping[str, Any],
    policy: FeaturePolicy,
) -> AccountModel:
    """Current direct account rules over the last successful inventory.

    Never union two accounts or apply a public listing as a positive grant.
    Alias and token rules are evaluated later, by request discovery.
    """
    flags = policy.effective(model)
    video = row.config["providers"].get(name, {}).get("video_generation", False)
    inputs, outputs = _account_modes(row, link, name, model, info)
    image = None
    operations: list[Operation] = []
    if row.rules.get(name, {}).get(model, True):
        if link.operation not in ("video", "image"):
            operations.append(link.operation)
        if video and info.get("output_video"):
            operations.append("video")
        image = _permitted_image(info, flags)
        if image:
            operations.append("image")
    return AccountModel(
        name=name,
        model=model,
        checked=checked,
        enabled=bool(operations),
        operations=operations,
        image=image,
        inputs=inputs,
        outputs=outputs,
        structured=flags["structured_output"] and info.get("structured_outputs"),
        reasoning=flags["reasoning_effort"] and info.get("reasoning"),
    )
