"""Native OpenAI image generation. Only the official API key adapter uses this."""

import re

import content_files
import image_inputs
from async_work import compute
from settings import OPENAI_BASE

# Offer sizes that fit the router's bounded inline media transport. The model
# catalog determines availability. Never select another model on a failure.
SIZES = (
    "1024x1024",
    "1536x1536",
    "1536x1024",
    "1536x864",
    "2048x1152",
    "1024x1536",
    "864x1536",
    "1152x2048",
)
QUALITIES = ("low", "medium", "high")
EXTENDED_QUALITIES = (*QUALITIES, "xhigh", "max")
MODELS = re.compile(r"gpt-image-2(?:\.[56]-(?:flare|sunburst))?(?:-\d{4}-\d{2}-\d{2})?")


def translate(request, limit, *, responses, opaque=False):
    prompt, urls = image_inputs.prompt_and_urls(request)
    config = request.get("image", {})
    options = {"output_format": "png"}
    if opaque:
        options["background"] = "opaque"
    for field in ("size", "quality"):
        if field in config:
            options[field] = config[field]
    mask = config.get("mask")
    model = request["model"]
    if not responses:
        data = {"model": model, "prompt": prompt, "n": 1, **options}
        if not urls:
            return OPENAI_BASE + "/images/generations", data
        # The JSON edits endpoint accepts inline data URLs, including for masks.
        # This also supports generating a new composition from references only.
        data["images"] = [{"image_url": url} for url in urls]
        data["store"] = False
        if mask:
            data["mask"] = {"image_url": mask}
        return OPENAI_BASE + "/images/edits", data
    # This is a fixed provider-hosted operation, never a caller-supplied tool.
    action = "edit" if image_inputs.layout(request, len(urls)).edit else "generate"
    tool = {"type": "image_generation", "action": action, **options}
    if mask:
        tool["input_image_mask"] = {"image_url": mask}
    inputs = prompt
    if urls:
        inputs = [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    *({"type": "input_image", "image_url": url} for url in urls),
                ],
            }
        ]
    return OPENAI_BASE + "/responses", {
        "model": model,
        "input": inputs,
        "store": False,
        "max_output_tokens": limit,
        "max_tool_calls": 1,
        "tools": [tool],
        "tool_choice": {"type": "image_generation"},
    }


def extract(body, *, responses):
    if not isinstance(body, dict) or body.get("error"):
        raise content_files.FileProblem("invalid_provider_response")
    if responses:
        if body.get("status") == "incomplete":
            raise content_files.FileProblem("image_generation_incomplete")
        output = body.get("output")
        if body.get("status") != "completed" or not isinstance(output, list):
            raise content_files.FileProblem("invalid_provider_response")
        calls = []
        for item in output:
            if not isinstance(item, dict):
                raise content_files.FileProblem("invalid_provider_response")
            if item.get("type") == "image_generation_call":
                calls.append(item)
            if item.get("type") == "message" and any(
                isinstance(p, dict) and p.get("type") == "refusal"
                for p in item.get("content") or ()
            ):
                raise content_files.FileProblem("image_generation_refused")
        if len(calls) != 1 or calls[0].get("status") != "completed":
            raise content_files.FileProblem("image_output_missing")
        encoded = calls[0].get("result")
    else:
        items = body.get("data")
        if (
            not isinstance(items, list)
            or len(items) != 1
            or not isinstance(items[0], dict)
        ):
            raise content_files.FileProblem("image_output_missing")
        encoded = items[0].get("b64_json")
    # Do not fetch remote URLs or forward tool metadata, prompt rewrites or IDs.
    if not isinstance(encoded, str) or not encoded:
        raise content_files.FileProblem("image_output_missing")
    return encoded


async def checked_image(body, *, responses, options, preserve=None):
    encoded = await compute(extract, body, responses=responses)
    return await content_files.checked_picture(
        encoded, expected="png", size=options.get("size", "auto"), preserve=preserve
    )
