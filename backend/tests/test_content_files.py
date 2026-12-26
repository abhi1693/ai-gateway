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


@pytest.mark.parametrize(
    "options,code",
    [
        ({"output_file": None}, "unsupported_output_format"),
        ({"output_file": {"format": "mp4"}}, "video_model_required"),
        ({"output_file": {"format": "wav"}}, "audio_model_required"),
        ({"output_file": {"format": "pdf", "path": "x"}}, "unsupported_output_format"),
        (
            {"output_file": {"format": "txt", "filename": "a.pdf"}},
            "unsupported_file_type",
        ),
        (
            {"output_file": {"format": "txt", "filename": "../a.txt"}},
            "invalid_attachment",
        ),
        (
            {"modalities": ["video"], "video": {"duration": True}},
            "unsupported_video_options",
        ),
        ({"audio": {"format": "wav", "voice": "a"}}, "invalid_modalities"),
        (
            {"modalities": ["audio"], "audio": {"format": "mp3", "voice": "bad name"}},
            "invalid_modalities",
        ),
        ({"modalities": ["image", "video"]}, "invalid_modalities"),
        (
            {"modalities": ["video"], "output_file": {"format": "pdf"}},
            "invalid_modalities",
        ),
        ({"include_input": 1}, "invalid_request"),
        ({"include_input": True, "stream": True}, "file_stream_unsupported"),
    ],
)
def test_rejects_incompatible_output_requests(options, code):
    data = {"messages": [{"role": "user", "content": "hello"}], **options}
    with pytest.raises(files.FileProblem, match=f"^{code}$"):
        files.validate(data, 100)


@pytest.mark.parametrize(
    "part,code",
    [
        (None, "invalid_attachment"),
        ({"type": "file", "file": "data"}, "invalid_attachment"),
        (
            {"type": "file", "file": {"filename": "missing.txt"}},
            "unsupported_file_type",
        ),
        (
            {"type": "image_url", "image_url": {"url": "data:image/png,YWJj"}},
            "invalid_attachment",
        ),
        (
            {"type": "image_url", "image_url": {"url": "data:audio/wav;base64,YWJj"}},
            "unsupported_file_type",
        ),
        (
            {
                "type": "file",
                "file": {
                    "filename": "a.txt",
                    "file_data": "data:image/png;base64,YWJj",
                },
            },
            "invalid_file",
        ),
    ],
)
def test_rejects_malformed_attachments(part, code):
    with pytest.raises(files.FileProblem, match=f"^{code}$"):
        files.part_info(part)


def test_attachment_limits_and_audio_round_trip(monkeypatch):
    monkeypatch.setattr(files, "WIRE_LIMIT", 3)
    with pytest.raises(files.FileProblem, match="^file_too_large$"):
        files.size_of("YWJjZA==")
    with pytest.raises(files.FileProblem, match="^invalid_attachment$"):
        files.size_of("")
    audio = files.media_part("mp3", "YWJj")
    assert files.part_info(audio) == ("audio.mp3", "mp3", "YWJj", 3)
    request = {"messages": [{"role": "assistant", "content": [audio]}]}
    with pytest.raises(files.FileProblem, match="^invalid_attachment$"):
        files.validate(request, 100)


def test_image_request_rejects_provider_specific_detail():
    image = files.media_part("png", "YWJj")
    image["image_url"]["detail"] = "high"
    parts = [{"type": "text", "text": "edit"}, image]
    data = {"modalities": ["image"], "messages": [{"role": "user", "content": parts}]}
    with pytest.raises(files.FileProblem, match="^unsupported_image_options$"):
        files.validate(data, 100)


@pytest.mark.parametrize(
    "message",
    [
        {"images": []},
        {"videos": [{"video_url": "private"}]},
        {"audio": "private"},
        {"audio": {"format": "mp3", "data": "YWJj"}},
        {"audio": {"data": 42}},
        {"audio": {"data": "YWJj"}},
    ],
)
async def test_delivery_rejects_invalid_provider_media(message):
    delivery = files.Delivery(None, "audio", "wav", None)
    with pytest.raises(files.FileProblem, match="^invalid_provider_file$"):
        await files.finish(
            {"choices": [{"message": message}]}, delivery, checked_media=False
        )


@pytest.mark.parametrize(
    "choice,code",
    [
        ({"message": {"refusal": "declined"}}, "file_output_missing"),
        (
            {"message": {"content": "partial"}, "finish_reason": "length"},
            "file_output_missing",
        ),
        ({"message": {"content": "no audio"}}, "audio_output_missing"),
    ],
)
async def test_audio_delivery_requires_completed_audio(choice, code):
    delivery = files.Delivery(None, "audio", "wav", None)
    with pytest.raises(files.FileProblem, match=f"^{code}$"):
        await files.finish({"choices": [choice]}, delivery, checked_media=True)


async def test_document_delivery_exports_named_file_and_counts_prompt():
    prompt = files.history([{"role": "user", "name": "guest", "content": "write"}])
    doc = {"format": "txt", "filename": "note.txt"}
    files.validate({"messages": prompt, "output_file": doc}, 100)
    delivery = files.Delivery(doc, None, None, prompt)
    message = {"content": "abc"}
    body = {"choices": [{"message": message}]}
    size = await files.finish(body, delivery, checked_media=False)
    url = "data:text/plain;base64,YWJj"
    assert message["files"] == [
        {"type": "file", "file": {"filename": "note.txt", "file_data": url}}
    ]
    assert body["input_messages"] == [
        {"role": "user", "name": "guest", "content": "write"}
    ]
    assert size == len(url) + len("write")
    with pytest.raises(files.FileProblem, match="^file_output_missing$"):
        await files.finish(
            {"choices": [{"message": {"content": " "}}]}, delivery, checked_media=False
        )


def test_unknown_parser_errors_never_become_public_codes():
    assert files.problem_code(files.FileProblem("private detail")) == "invalid_request"


def test_image_options_require_image_output():
    with pytest.raises(files.FileProblem, match="^unsupported_image_options$"):
        files.image_options({"modalities": ["text"]}, [])


def test_provider_file_count_spans_choices():
    image = files.media_part("png", "YWJj")
    choices = [{"message": {"images": [image]}} for _ in range(files.MAX_FILES + 1)]
    with pytest.raises(files.FileProblem, match="^invalid_provider_file$"):
        files.provider_media(choices, files.Delivery(None, "image", None, None))


@pytest.mark.parametrize("program", ["raise SystemExit(1)", "print('private detail')"])
async def test_broken_parser_process_returns_only_a_public_error(
    tmp_path, monkeypatch, program
):
    worker = tmp_path / "worker.py"
    worker.write_text(program)
    monkeypatch.setattr(files, "WORKER", worker)
    with pytest.raises(files.FileProblem, match="^file_processing_failed$"):
        await files.worker({"op": "extract", "files": []})


async def test_image_preservation_never_falls_back_to_provider_bytes(
    tmp_path, monkeypatch
):
    worker = tmp_path / "worker.py"
    worker.write_text("""print('{"ext":"png"}')""")
    monkeypatch.setattr(files, "WORKER", worker)
    with pytest.raises(files.FileProblem, match="^image_preservation_failed$"):
        await files.checked_picture("YWJj", expected="png", preserve=("source", "mask"))


@pytest.mark.parametrize("already_exited", [True, False])
async def test_cancelled_parser_drains_pipes_even_if_process_exits(
    monkeypatch, already_exited
):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    started = asyncio.Event()
    drained = asyncio.Event()

    async def communicate(payload=None):
        if payload is None:
            drained.set()
            return b"", None
        started.set()
        await asyncio.Future()

    process = Mock(returncode=None, communicate=communicate)
    if already_exited:
        process.kill.side_effect = ProcessLookupError
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    task = asyncio.create_task(files.worker({"op": "extract", "files": []}))
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    process.kill.assert_called_once_with()
    assert drained.is_set()
