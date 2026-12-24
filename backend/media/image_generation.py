"""OpenAI Images wire format over the shared image delivery pipeline."""

from typing import TYPE_CHECKING, Any

from concurrency.async_work import compute, json_response, unpack
from media import content_files, image_edits, openai_images

if TYPE_CHECKING:
    from fastapi import Response

PATH = "/v1/images/generations"
FIELDS = {
    "model",
    "prompt",
    "size",
    "quality",
    "n",
    "output_format",
    "response_format",
    "stream",
    "background",
}


def parse(data: object, *, endpoint: str) -> dict[str, Any]:
    edit = endpoint in image_edits.SOURCE_PATHS
    if endpoint == image_edits.VARIATIONS and isinstance(data, dict):
        data = image_edits.variation(data)
    allowed = FIELDS | {"images", "mask"} if edit else FIELDS
    if not isinstance(data, dict) or not {"model", "prompt"} <= data.keys() <= allowed:
        raise ValueError
    prompt = data["prompt"]
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError
    count = data.get("n", 1)
    if (
        type(count) is not int
        or count != 1
        or data.get("stream", False) is not False
        or data.get("response_format", "b64_json") != "b64_json"
        or data.get("background", "auto") != "auto"
    ):
        raise content_files.FileProblem("unsupported_image_generation_options")
    options = {
        key: data[key] for key in ("size", "quality") if data.get(key, "auto") != "auto"
    }
    if "output_format" in data:
        options["output_format"] = data["output_format"]
    content = image_edits.content(data, options) if edit else prompt
    return {
        "model": data["model"],
        "messages": [{"role": "user", "content": content}],
        "modalities": ["image"],
        "include_input": False,
        **({"image": options} if options else {}),
    }


def project(body: dict[str, Any]) -> dict[str, Any]:
    # Delivery has already validated the inline media and rejected missing images.
    url = body["choices"][0]["message"]["images"][0]["image_url"]["url"]
    header, _, encoded = url.partition(",")
    mime = header[5:].split(";")[0]
    result = {
        "created": body["created"],
        "data": [{"b64_json": encoded}],
        "output_format": mime.split("/")[1].removesuffix("+xml"),
    }
    if usage := body.get("usage"):
        result["usage"] = {
            public: usage[key]
            for key, public in (
                ("prompt_tokens", "input_tokens"),
                ("completion_tokens", "output_tokens"),
                ("total_tokens", "total_tokens"),
            )
            if key in usage
        }
    if "routing" in body:
        result["routing"] = body["routing"]
    return result


async def response(reply: "Response") -> "Response":
    if reply.status_code != 200:
        return reply
    result = await compute(project, await unpack(reply))
    return await json_response(
        result,
        size=len(reply.body),
        headers={k: v for k, v in reply.headers.items() if k != "content-length"},
    )


async def checked_result(
    body: object,
    options: dict[str, Any],
    *,
    via_tool: bool,
    preserve: tuple[str, str] | None,
) -> dict[str, Any]:
    """Accept exactly one inline result. Never follow URLs or expose provider metadata."""
    if not isinstance(body, dict) or body.get("error"):
        raise content_files.FileProblem("invalid_provider_response")
    if via_tool:
        encoded = await compute(openai_images.tool_result, body)
        options = options["tools"][0]
        item = {}
    else:
        items = body.get("data")
        if (
            not isinstance(items, list)
            or len(items) != 1
            or not isinstance(items[0], dict)
        ):
            raise content_files.FileProblem("image_output_missing")
        item = items[0]
        encoded = item.get("b64_json")
    expected = content_files.OUTPUT_IMAGES.get(options.get("output_format", ""))
    if "media_type" in item:
        declared = next(
            (
                ext
                for ext in content_files.OUTPUT_IMAGES.values()
                if content_files.OUTPUT_MEDIA[ext] == item["media_type"]
            ),
            None,
        )
        if not declared or (expected and expected != declared):
            raise content_files.FileProblem("invalid_provider_file")
        expected = declared
    return await content_files.checked_picture(
        encoded,
        expected=expected,
        size=options.get("size", "auto"),
        ratio=options.get("aspect_ratio"),
        preserve=preserve,
    )
