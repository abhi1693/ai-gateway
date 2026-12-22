"""Show executable media paths separately from each service's native specification."""

import json

from providers import ImageProfile
from providers.registry import builtin
from settings import FeaturePolicy, Strict

from catalog import visible_names

from .schema import Operation


def media_paths(offer):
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


def inventory_models(raw, features):
    """Read visible models with their facts and connection-specific policy."""
    inventory = json.loads(raw)
    policy = FeaturePolicy.model_validate(features)
    facts = inventory.get("facts", {})
    for model in visible_names(inventory["models"]):
        yield model, facts.get(model, {}), policy


def inventory_modes(info, direction):
    modes = ("text", "image", "audio", "video", "file")
    # A single positive flag (e.g. the hosted video tool) is not a complete
    # list of the base chat modalities. Only narrow it with explicit evidence.
    if all(f"{direction}_{key}" in info for key in modes):
        return [key for key in modes if info[f"{direction}_{key}"]]
    return None


def private_access(row, link, name, model, checked, info, policy: FeaturePolicy):
    """Current direct account rules over the last successful inventory.

    Never union two accounts or apply a public listing as a positive grant.
    Alias and token rules are evaluated later, by request discovery.
    """
    flags = policy.effective(model)
    video = row.config["providers"].get(name, {}).get("video_generation", False)
    inputs = inventory_modes(info, "input")
    outputs = inventory_modes(info, "output")
    if link.operation == "chat" and (service := builtin(link.provider)):
        channel = "subscription" if name in row.config["accounts"] else "api"
        if listing := service.listing(model, channel):
            inputs, outputs = listing.inventory_modes(info, inputs, outputs)
    image = None
    operations = []
    if row.rules.get(name, {}).get(model, True):
        if link.operation not in ("video", "image"):
            operations.append(link.operation)
        if video and info.get("output_video"):
            operations.append("video")
        if (
            flags["image_generation"]
            and info.get("output_image")
            and info.get("image_profile")
        ):
            image = ImageProfile.model_validate(info["image_profile"])
            image.image_editing &= flags["image_editing"]
            image.image_references &= flags["image_references"]
            image.image_mask &= image.image_editing and flags["image_mask"]
            image.image_preserve_unmasked &= image.image_mask
            if not image.image_references:
                image.image_max_inputs = int(image.image_editing)
            if image.image_min_inputs <= image.image_max_inputs:
                operations.append("image")
            else:
                image = None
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
