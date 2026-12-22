"""Translate bounded OpenAI image uploads into inline edit inputs."""

import base64

import content_files
from async_work import compute
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

PATH = "/v1/images/edits"


class UploadParser(MultiPartParser):
    # The gateway bounds the complete body. Keep private images off disk.
    spool_max_size = content_files.WIRE_LIMIT
    complete = False

    def on_end(self):
        self.complete = True


def upload(part):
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


def fields(form):
    data = {"images": []}
    total = 0
    for key, value in form.multi_items():
        if key in data:
            raise ValueError
        if isinstance(value, UploadFile):
            total += value.size
            if total > content_files.BYTES_LIMIT:
                raise content_files.FileProblem("image_input_limit")
            if key in ("image", "image[]"):
                data["images"].append(upload(value))
            elif key == "mask":
                data[key] = upload(value)
            else:
                raise ValueError
        else:
            if key == "n" and value == "1":
                value = 1
            elif key == "stream" and value == "false":
                value = False
            data[key] = value
    return data


async def multipart(headers, stream):
    parser = UploadParser(
        headers,
        stream,
        max_files=content_files.MAX_FILES,
        max_fields=12,
        max_part_size=content_files.TEXT_LIMIT,
    )
    try:
        form = await parser.parse()
    except MultiPartException:
        raise ValueError from None
    try:
        if not parser.complete:
            raise ValueError
        return await compute(fields, form)
    finally:
        await form.close()


def inline(item):
    if not isinstance(item, dict) or set(item) != {"image_url"}:
        raise content_files.FileProblem("invalid_image_input")
    url = item["image_url"]
    if not isinstance(url, str) or not url.startswith("data:image/"):
        raise content_files.FileProblem("invalid_image_input")
    return url


def content(data, options):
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
