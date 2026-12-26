"""Translate bounded OpenAI image uploads into inline edit inputs."""

import base64
from typing import Any

from media import content_files
from starlette.datastructures import FormData, UploadFile

PATH = "/v1/images/edits"
VARIATIONS = "/v1/images/variations"
SOURCE_PATHS = (PATH, VARIATIONS)


def variation(data: dict[str, Any]) -> dict[str, Any]:
    """Adapt a prompt-free variation to a single authorized image edit."""
    images = data.get("images")
    if (
        "prompt" in data
        or "mask" in data
        or not isinstance(images, list)
        or len(images) != 1
    ):
        raise content_files.FileProblem("invalid_image_variation")
    return {
        **data,
        "prompt": (
            "Create a distinct variation of the source image. Keep the main subject, "
            "visual style and any lettering recognizable. Vary the lighting, textures "
            "and fine details without adding text or unrelated objects."
        ),
    }


def upload(part: UploadFile) -> dict[str, str]:
    raw = part.file.read()
    mime = (part.content_type or "").lower()
    if mime in ("", "application/octet-stream"):
        if raw.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            mime = "image/webp"
        elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
    if not any(mime == content_files.MEDIA[ext] for ext in content_files.IMAGE_TYPES):
        raise content_files.FileProblem("invalid_image_input")
    return {"image_url": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")}


def _form_option(key: str, value: str) -> str | int | bool:
    if key == "n" and value == "1":
        return 1
    if key == "stream" and value == "false":
        return False
    return value


def _upload_total(total: int, part: UploadFile) -> int:
    if part.size is None or part.size < 0:
        raise content_files.FileProblem("invalid_image_input")
    total += part.size
    if total > content_files.BYTES_LIMIT:
        raise content_files.FileProblem("image_input_limit")
    return total


def fields(form: FormData) -> dict[str, Any]:
    images: list[dict[str, str]] = []
    data: dict[str, Any] = {"images": images}
    total = 0
    for key, value in form.multi_items():
        if key in data:
            raise ValueError
        if not isinstance(value, UploadFile):
            data[key] = _form_option(key, value)
            continue
        total = _upload_total(total, value)
        if key in ("image", "image[]"):
            images.append(upload(value))
        elif key == "mask":
            data[key] = upload(value)
        else:
            raise ValueError
    return data


def inline(item: object) -> str:
    if not isinstance(item, dict) or set(item) != {"image_url"}:
        raise content_files.FileProblem("invalid_image_input")
    url = item["image_url"]
    if not isinstance(url, str) or not url.startswith("data:image/"):
        raise content_files.FileProblem("invalid_image_input")
    return url


def content(data: dict[str, Any], options: dict[str, Any]) -> list[dict[str, Any]]:
    images = data.get("images")
    if not isinstance(images, list) or not images:
        raise content_files.FileProblem("image_source_required")
    if len(images) + int("mask" in data) > content_files.MAX_FILES:
        raise content_files.FileProblem("image_input_limit")
    options["action"] = "edit"
    if "mask" in data:
        options["mask"] = inline(data["mask"])
    return [
        {"type": "text", "text": data["prompt"]},
        *({"type": "image_url", "image_url": {"url": inline(item)}} for item in images),
    ]
