"""Attachment validation, prompt echoes and provider response projection."""

import pytest
from media import content_files as files


def test_prompt_echo_omits_attachment_content():
    parts = [
        {"type": "text", "text": "Read this"},
        {"type": "file", "file": {"filename": "note.txt", "file_data": "YWJj"}},
    ]
    messages = [{"role": "user", "content": parts}]
    assert files.history(messages) == [
        {
            "role": "user",
            "content": "Read this",
            "attachments": [
                {"filename": "note.txt", "mime_type": "text/plain", "bytes": 3}
            ],
        }
    ]
    normalized = files.normalize(messages, files.collect(messages), ["abc"])
    assert normalized[0]["content"].endswith(
        '{"filename": "note.txt", "content": "abc"}'
    )
    assert messages[0]["content"] == parts


def test_attachment_text_limit_discounts_only_encoded_bytes():
    part = {"type": "file", "file": {"filename": "note.txt", "file_data": "YWJj"}}
    request = {"messages": [{"role": "user", "content": [part]}]}
    files.validate(request, files.TEXT_LIMIT + 4)
    with pytest.raises(OverflowError):
        files.validate(request, files.TEXT_LIMIT + 5)


@pytest.mark.parametrize(
    "kind,mime,name",
    [("image_url", "image/png", "image.png"), ("video_url", "video/mp4", "video.mp4")],
)
def test_inline_media_part_info_accepts_only_valid_url_fields(kind, mime, name):
    part = {"type": kind, kind: {"url": f"data:{mime};base64,YWJj"}}
    assert files.part_info(part) == (name, name.rsplit(".", 1)[1], "YWJj", 3)
    with pytest.raises(files.FileProblem, match="^invalid_attachment$"):
        files.part_info({"type": kind, kind: {**part[kind], "extra": True}})


@pytest.mark.parametrize("audio_format", ["wav", "mp3"])
def test_audio_part_info_accepts_only_supported_format_and_exact_fields(audio_format):
    audio = {"format": audio_format, "data": "YWJj"}
    assert files.part_info({"type": "input_audio", "input_audio": audio}) == (
        f"audio.{audio_format}",
        audio_format,
        "YWJj",
        3,
    )
    for invalid in ({**audio, "extra": True}, {**audio, "format": "flac"}):
        with pytest.raises(files.FileProblem, match="^unsupported_file_type$"):
            files.part_info({"type": "input_audio", "input_audio": invalid})


@pytest.mark.parametrize(
    "modes,code", [(["text"], "file_too_large"), (["image"], "image_input_limit")]
)
def test_file_count_is_shared_across_messages(modes, code):
    part = files.media_part("png", "YWJj")
    request = {
        "modalities": modes,
        "messages": [
            {"role": "user", "content": [part] * files.MAX_FILES},
            {"role": "user", "content": [part]},
        ],
    }
    with pytest.raises(files.FileProblem, match=f"^{code}$"):
        files.validate(request, 500)


def test_provider_media_keeps_only_public_fields():
    image = files.media_part("png", "YWJj")
    message = {
        "images": [{**image, "path": "private"}],
        "audio": {"data": "ZA==", "transcript": "hello", "path": "private"},
    }
    delivery = files.Delivery(None, "audio", "wav", None)
    assert files.provider_media([{"message": message}], delivery) == [
        ("png", "YWJj"),
        ("wav", "ZA=="),
    ]
    assert message == {
        "images": [image],
        "audio": {"format": "wav", "data": "ZA==", "transcript": "hello"},
    }


@pytest.mark.parametrize("images", ["x", {"url": "private"}, [1, 2]])
async def test_single_image_delivery_rejects_invalid_collections(images):
    delivery = files.Delivery(None, "image", None, None, single_image=True)
    body = {"choices": [{"message": {"images": images}}]}
    with pytest.raises(files.FileProblem, match="^invalid_provider_file$"):
        await files.finish(body, delivery, checked_media=True)
