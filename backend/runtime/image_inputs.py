"""Roles for inline images. Keep binary data out of decisions, logs and history."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

FEATURES = ("image_generation", "image_editing", "image_references", "image_mask")
RATIO = r"^[1-9][0-9]{0,2}(\.[0-9]{1,3})?:[1-9][0-9]{0,2}(\.[0-9]{1,3})?$"
MAX_PIXELS = 32 * 1024**2


def valid_ratio(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(RATIO, value) is not None


@dataclass(frozen=True, slots=True)
class Layout:
    edit: bool
    references: int
    mask: bool

    @property
    def count(self) -> int:
        return int(self.edit) + self.references

    def roles(self) -> Iterator[str]:
        if self.edit:
            yield "source"
        for _ in range(self.references):
            yield "reference"
        if self.mask:
            yield "mask"

    def instructions(self) -> str:
        if not self.count:
            return ""
        if not self.edit:
            return "Generate a new image. Use all attached images as visual references only."
        text = (
            "Image 1 is the source. Edit only the requested elements in this image. "
            "Preserve the rest, including layout, text, colors and framing."
        )
        if self.references:
            text += (
                " All subsequent images are visual references in order, starting with "
                "reference 1 (image 2). Match the supplied artwork faithfully."
            )
        if self.mask:
            text += " Limit the edit to the transparent area of the source mask."
        return text


def layout(data: Mapping[str, Any], count: int | None = None) -> Layout | None:
    """Use the first input as the source unless the caller requests a new image."""
    if "image" not in data.get("modalities", ()):
        return None
    if count is None:
        count = sum(
            1
            for msg in data.get("messages", ())
            if isinstance(msg["content"], list)
            for part in msg["content"]
            if part["type"] == "image_url"
        )
    options = data.get("image", {})
    edit = options.get("action", "edit" if count else "generate") == "edit"
    return Layout(edit, count - int(edit), "mask" in options)


def require_layout(data: Mapping[str, Any], count: int | None = None) -> Layout:
    plan = layout(data, count)
    if plan is None:
        raise ValueError("Expected image output")
    return plan


def requested(data: Mapping[str, Any]) -> dict[str, bool]:
    plan = layout(data)
    if plan is None:
        return {}
    return {
        "image_generation": True,
        "image_editing": plan.edit,
        "image_references": plan.references > 0,
        "image_mask": plan.mask,
    }


def prompt_and_urls(request: Mapping[str, Any]) -> tuple[str, list[str]]:
    """Read only normalized, validated text and image parts."""
    content = request["messages"][0]["content"]
    if isinstance(content, str):
        return content, []
    text, urls = [], []
    for part in content:
        if part["type"] == "text":
            text.append(part["text"])
        elif part["type"] == "image_url":
            urls.append(part["image_url"]["url"])
        else:
            raise ValueError("Unexpected image input")
    prompt = "\n\n".join(text)
    if urls:
        plan = require_layout(request, len(urls))
        prompt = plan.instructions() + "\n\n" + prompt
    return prompt, urls


def chat_request(request: Mapping[str, Any]) -> dict[str, Any]:
    """Compatible chat providers take ordered image_url parts, without router options."""
    data = dict(request)
    options = data.pop("image", {})
    if options.keys() - {"action"}:
        raise ValueError("Unsupported image settings")
    plan = layout(request)
    if plan and plan.count:
        (message,) = request["messages"]
        data["messages"] = [
            {
                **message,
                "content": [
                    {"type": "text", "text": plan.instructions()},
                    *message["content"],
                ],
            }
        ]
    return data


MAX_PROMPT = 32_000


def unsupported_native(
    request: Mapping[str, Any], *, min_tokens: int | None, max_tokens: int | None
) -> str | None:
    allowed = {"model", "messages", "modalities", "image", "stream"}
    if min_tokens is not None:
        allowed.update(("max_tokens", "max_completion_tokens"))
        limit = request.get(
            "max_completion_tokens", request.get("max_tokens", max_tokens)
        )
        if limit is not None and (type(limit) is not int or limit < min_tokens):
            return "invalid_token_limit"
    messages = request.get("messages", [])
    if (
        request.keys() - allowed
        or len(messages) != 1
        or messages[0].keys() != {"role", "content"}
        or messages[0]["role"] != "user"
    ):
        return "unsupported_image_request"
    prompt, _ = prompt_and_urls(request)
    if not prompt.strip():
        return "image_instruction_required"
    if len(prompt) > MAX_PROMPT:
        return "image_prompt_too_long"
    return None
