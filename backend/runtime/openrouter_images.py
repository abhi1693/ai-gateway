"""OpenRouter's dedicated Images API. Catalog entries never supply a request URL."""

import content_files
import image_inputs
from providers.capabilities import Capabilities, modalities
from settings import OPENROUTER_BASE

IMAGES = OPENROUTER_BASE + "/images"


def capability(row):
    """Intersect supported_parameters with the router's inline raster limits."""
    if "text" not in (modalities(row, "input") or ()) or "image" not in (
        modalities(row, "output") or ()
    ):
        return None
    params = row.get("supported_parameters")
    if not isinstance(params, dict):
        return None

    def choices(key):
        field = params.get(key)
        if isinstance(field, dict) and field.get("type") == "enum":
            values = field.get("values")
            if isinstance(values, list):
                return tuple(dict.fromkeys(v for v in values if isinstance(v, str)))
        return ()

    output = None
    if "output_format" in params:
        allowed = choices("output_format")
        output = next((fmt for fmt in ("png", "jpeg", "webp") if fmt in allowed), None)
        if not output:
            return None
    # A markup overlay has different semantics from a transparency mask.
    # Do not translate a mask into either markup or another reference.
    refs = params.get("input_references")
    low, high, edge, pixels = 0, 0, 1, image_inputs.MAX_PIXELS
    if refs is not None:
        if (
            not isinstance(refs, dict)
            or refs.get("type") != "range"
            or "image" not in (modalities(row, "input") or ())
        ):
            return None
        low, high = refs.get("min"), refs.get("max")
        edge, pixels = refs.get("min_edge", edge), refs.get("max_pixels", pixels)
        if (
            not all(type(n) is int for n in (low, high, edge, pixels))
            or not 0 <= low <= min(content_files.MAX_FILES, high)
            or edge < 1
            or edge**2 > min(pixels, image_inputs.MAX_PIXELS)
        ):
            return None
    return Capabilities(
        protocol="openrouter_images",
        inputs=("text", "image") if high else ("text",),
        outputs=("image",),
        image_format=output,
        image_min_inputs=low,
        image_max_inputs=min(high, content_files.MAX_FILES),
        image_min_edge=edge,
        image_max_pixels=min(pixels, image_inputs.MAX_PIXELS),
        image_ratios=tuple(
            r for r in choices("aspect_ratio") if image_inputs.valid_ratio(r)
        ),
        image_qualities=tuple(
            q
            for q in ("low", "medium", "high", "xhigh", "max")
            if q in choices("quality")
        ),
        streaming=False,
        web_search=False,
        structured=False,
        efforts=(),
        # Counts are returned only when available. Avoid token-limited paths.
        usage=False,
    )


def translate(request, support):
    prompt, urls = image_inputs.prompt_and_urls(request)
    data = {"model": request["model"], "prompt": prompt, "response_format": "b64_json"}
    if support.image_format:
        data["output_format"] = support.image_format
    if urls:
        data["input_references"] = [
            {"type": "image_url", "image_url": {"url": url}} for url in urls
        ]
    options = request.get("image", {})
    for field in ("quality", "aspect_ratio"):
        if field in options and options[field] != "auto":
            data[field] = options[field]
    return IMAGES, data


async def checked_image(body, options):
    if not isinstance(body, dict) or body.get("error"):
        raise content_files.FileProblem("invalid_provider_response")
    items = body.get("data")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise content_files.FileProblem("image_output_missing")
    item = items[0]
    expected = {"jpeg": "jpg", "webp": "webp", "png": "png"}.get(
        options.get("output_format")
    )
    if "media_type" in item:
        declared = next(
            (
                ext
                for ext in content_files.IMAGE_TYPES
                if content_files.MEDIA[ext] == item["media_type"]
            ),
            None,
        )
        if not declared or (expected and expected != declared):
            raise content_files.FileProblem("invalid_provider_file")
        expected = declared
    return await content_files.checked_picture(
        item.get("b64_json"), expected=expected, ratio=options.get("aspect_ratio")
    )
