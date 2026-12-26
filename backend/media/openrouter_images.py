"""OpenRouter's dedicated Images API. Catalog entries never supply a request URL."""

from collections.abc import Mapping
from typing import Any

from config.settings import OPENROUTER_BASE
from media import content_files, image_inputs
from models.capabilities import Capabilities, modalities

IMAGES = OPENROUTER_BASE + "/images"


def _choices(field: object) -> tuple[str, ...]:
    if isinstance(field, dict) and field.get("type") == "enum":
        values = field.get("values")
        if isinstance(values, list):
            return tuple(dict.fromkeys(v for v in values if isinstance(v, str)))
    return ()


def _reference_limits(
    refs: object, accepts_images: bool
) -> tuple[int, int, int, int] | None:
    # A markup overlay has different semantics from a transparency mask.
    # Do not translate a mask into either markup or another reference.
    low, high, edge, pixels = 0, 0, 1, image_inputs.MAX_PIXELS
    if refs is not None:
        if (
            not isinstance(refs, dict)
            or refs.get("type") != "range"
            or not accepts_images
        ):
            return None
        minimum, maximum = refs.get("min"), refs.get("max")
        edge, pixels = refs.get("min_edge", edge), refs.get("max_pixels", pixels)
        if (
            type(minimum) is not int
            or type(maximum) is not int
            or type(edge) is not int
            or type(pixels) is not int
            or not 0 <= minimum <= min(content_files.MAX_FILES, maximum)
            or edge < 1
            or edge**2 > min(pixels, image_inputs.MAX_PIXELS)
        ):
            return None
        low, high = minimum, maximum
    return low, high, edge, pixels


def capability(row: Mapping[str, object]) -> Capabilities | None:
    """Intersect supported_parameters with the router's inline image limits."""
    inputs = modalities(row, "input") or ()
    if "text" not in inputs or "image" not in (modalities(row, "output") or ()):
        return None
    params = row.get("supported_parameters")
    if not isinstance(params, dict):
        return None

    formats: tuple[str, ...] = ()
    if "output_format" in params:
        allowed = _choices(params["output_format"])
        formats = tuple(fmt for fmt in content_files.OUTPUT_IMAGES if fmt in allowed)
        if not formats:
            return None
    bounds = _reference_limits(params.get("input_references"), "image" in inputs)
    if bounds is None:
        return None
    low, high, edge, pixels = bounds
    qualities = _choices(params.get("quality"))
    return Capabilities(
        protocol="openrouter_images",
        inputs=("text", "image") if high else ("text",),
        outputs=("image",),
        image_output_formats=formats,
        image_min_inputs=low,
        image_max_inputs=min(high, content_files.MAX_FILES),
        image_min_edge=edge,
        image_max_pixels=min(pixels, image_inputs.MAX_PIXELS),
        image_ratios=tuple(
            r
            for r in _choices(params.get("aspect_ratio"))
            if image_inputs.valid_ratio(r)
        ),
        image_qualities=tuple(
            q for q in ("low", "medium", "high", "xhigh", "max") if q in qualities
        ),
        streaming=False,
        web_search=False,
        structured=False,
        efforts=(),
        # Counts are returned only when available. Avoid token-limited paths.
        usage=False,
    )


def translate(
    request: dict[str, Any], support: Capabilities
) -> tuple[str, dict[str, Any]]:
    prompt, urls = image_inputs.prompt_and_urls(request)
    data = {"model": request["model"], "prompt": prompt, "response_format": "b64_json"}
    options = request.get("image", {})
    if formats := support.image_output_formats:
        data["output_format"] = options.get("output_format", formats[0])
    if urls:
        data["input_references"] = [
            {"type": "image_url", "image_url": {"url": url}} for url in urls
        ]
    for field in ("quality", "aspect_ratio"):
        if field in options and options[field] != "auto":
            data[field] = options[field]
    return IMAGES, data
