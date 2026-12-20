"""Show executable media paths separately from each service's native specification."""

from typing import Literal

from providers import Capabilities, ImageProfile, definition
from settings import FEATURE_DEFAULTS, OPENAI_BASE, FeaturePolicy, Provider, Strict

from .schema import Operation


class MediaWorkflow(Strict):
    operation: Literal["image", "video"]
    method: Literal[
        "codex",
        "openai_images",
        "openai_responses_image",
        "openai_hosted",
        "openrouter_images",
        "video",
    ]
    image: ImageProfile | None = None
    ratios: list[str] | None = None
    durations: list[int] | None = None


def media_paths(offer):
    """Reflect the same official adapter definitions used by OPTIONS.

    No account or credential is created. Opt-in paths still need authorization
    and a matching listing in the selected workspace before dispatch.
    """
    if offer.provider == "openrouter":
        if offer.facts.operation == "video":
            return [
                MediaWorkflow(
                    operation="video",
                    method="video",
                    ratios=offer.facts.ratios,
                    durations=offer.facts.durations,
                )
            ]
        if offer.facts.operation == "image":
            return [MediaWorkflow(operation="image", method="openrouter_images")]
    if offer.provider != "openai":
        return []
    if offer.channel == "subscription":
        codex = Capabilities(inputs=("text", "image"), outputs=("text", "image"))
        return [
            MediaWorkflow(
                operation="image",
                method="codex",
                image=codex.image_profile(FEATURE_DEFAULTS.model_dump()),
            )
        ]
    service = definition(OPENAI_BASE)
    caps = service.capabilities(
        {"id": offer.upstream_id},
        provider=Provider(base_url=OPENAI_BASE, video_generation=True),
    )
    paths = []
    image = caps if caps.image_only else caps.image
    if image:
        paths.append(
            MediaWorkflow(
                operation="image",
                method=image.protocol,
                image=image.image_profile(FEATURE_DEFAULTS.model_dump()),
            )
        )
    if video := caps.video:
        paths.append(
            MediaWorkflow(
                operation="video",
                method=video.protocol,
                ratios=list(video.video_ratios),
                durations=list(video.video_durations),
            )
        )
    return paths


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
    Pool, route and token rules are evaluated later, by request discovery.
    """
    flags = policy.effective(model)
    video = row.config["providers"].get(name, {}).get("video_generation", False)
    inputs = inventory_modes(info, "input")
    outputs = inventory_modes(info, "output")
    if link.provider == "openai" and link.operation == "chat":
        if name in row.config["accounts"]:
            inputs = ["text", "image"] if info.get("input_image", True) else ["text"]
            outputs = ["text"]
        else:
            caps = definition(OPENAI_BASE).capabilities(
                {"id": model}, provider=Provider(base_url=OPENAI_BASE)
            )
            if inputs is None and caps.inputs is not None:
                inputs = list(caps.inputs)
            if outputs is None and caps.outputs is not None:
                outputs = list(caps.outputs)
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
