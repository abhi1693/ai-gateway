"""Native OpenAI image generation. Only the official API key adapter uses this."""

import re

import content_files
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
MAX_PROMPT = 32_000


def unsupported(request, *, responses, max_tokens):
    allowed = {"model", "messages", "modalities", "image", "stream"}
    if responses:
        allowed.update(("max_tokens", "max_completion_tokens"))
        limit = request.get(
            "max_completion_tokens", request.get("max_tokens", max_tokens)
        )
        if limit is not None and (type(limit) is not int or limit < 16):
            return "invalid_token_limit"
    messages = request.get("messages", [])
    if (
        request.keys() - allowed
        or len(messages) != 1
        or messages[0].keys() != {"role", "content"}
        or messages[0]["role"] != "user"
        or not isinstance(messages[0]["content"], str)
        or not messages[0]["content"].strip()
    ):
        return "unsupported_image_request"
    if len(messages[0]["content"]) > MAX_PROMPT:
        return "image_prompt_too_long"
    return None


def translate(request, limit, *, responses):
    prompt = request["messages"][0]["content"]
    options = {"output_format": "png", **request.get("image", {})}
    model = request["model"]
    if not responses:
        return OPENAI_BASE + "/images/generations", {
            "model": model,
            "prompt": prompt,
            "n": 1,
            **options,
        }
    # This is a fixed provider-hosted operation, never a caller-supplied tool.
    return OPENAI_BASE + "/responses", {
        "model": model,
        "input": prompt,
        "store": False,
        "max_output_tokens": limit,
        "max_tool_calls": 1,
        "tools": [{"type": "image_generation", "action": "generate", **options}],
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


async def checked_image(body, *, responses, options):
    encoded = await compute(extract, body, responses=responses)
    try:
        await content_files.worker(
            {
                "op": "check_image",
                "data": encoded,
                "size": options.get("size", "auto"),
            }
        )
    except content_files.FileProblem as exc:
        if str(exc) == "image_size_mismatch":
            raise
        raise content_files.FileProblem("invalid_provider_file") from None
    return await compute(content_files.media_part, "png", encoded)
