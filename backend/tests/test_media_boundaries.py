"""Exercise invalid media input and failure paths before publishing provider output."""

import io
import json
from types import SimpleNamespace

import httpx
import pytest
from media import (
    content_files,
    image_edits,
    image_generation,
    image_inputs,
    openai_images,
    openrouter_images,
    speech,
    transcription,
)
from providers import definition
from starlette.datastructures import FormData, Headers, UploadFile
from test_image_inputs import LOGO, SOURCE, STYLE
from test_openrouter_images import ROW
from test_speech import wav


def upload(raw, mime=None):
    headers = Headers({"content-type": mime}) if mime else None
    return UploadFile(
        io.BytesIO(raw), size=len(raw), filename="private", headers=headers
    )


def test_transcription_falls_back_to_mime_and_strips_the_original_filename():
    raw = wav()
    form = FormData({"model": "m", "file": upload(raw, "audio/x-wav")})
    file, data = transcription.fields(form)
    assert file == ("audio.wav", raw, "audio/wav")
    assert data["model"] == "m"


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({}, "missing_audio_file"),
        ({"file": upload(b"data", "text/plain")}, "unsupported_audio_file"),
        (
            {"file": upload(wav(), "audio/wav"), "language": "en-GB"},
            "invalid_audio_language",
        ),
    ],
)
def test_invalid_transcription_uploads_cannot_reach_a_provider(options, code):
    form = FormData({"model": "m", **options})
    with pytest.raises(content_files.FileProblem, match=code):
        transcription.fields(form)


def test_transcription_requires_a_printable_model():
    form = FormData({"model": "bad\nmodel", "file": upload(wav(), "audio/wav")})
    with pytest.raises(ValueError):
        transcription.fields(form)


@pytest.mark.parametrize(
    ("mime", "body", "has_adapter", "error"),
    [
        ("text/plain", {}, True, ValueError),
        ("application/json", {"error": {"message": "private"}}, True, ValueError),
        ("application/json", {"text": "private"}, False, ValueError),
        ("application/json", {"text": []}, True, TypeError),
    ],
)
async def test_transcription_accepts_only_text_from_the_selected_adapter(
    mime, body, has_adapter, error
):
    call = SimpleNamespace(
        transcription_adapter=(
            definition("https://custom.example/v1") if has_adapter else None
        )
    )
    response = httpx.Response(200, json=body)
    with pytest.raises(error):
        await transcription.receive(response, mime, call)


@pytest.mark.parametrize(
    "options",
    [
        {"extra": True},
        {"model": "m" * 513},
        {"voice": "bad\nvoice"},
        {"instructions": " "},
    ],
)
def test_invalid_speech_controls(options):
    raw = json.dumps(
        {"model": "m", "voice": "voice", "input": "hello", **options}
    ).encode()
    with pytest.raises(ValueError):
        speech.parse(raw)


async def test_empty_speech_body_cannot_be_downloaded():
    adapter = definition("https://custom.example/v1")
    call = SimpleNamespace(
        speech_adapter=adapter, delivery=SimpleNamespace(audio_format="mp3"), meter=None
    )
    response = httpx.Response(200, content=b"")
    with pytest.raises(ValueError):
        await speech.receive(response, "audio/mpeg", call)


def test_image_uploads_without_mime_use_format_signatures_in_source_order():
    import base64

    sources = (SOURCE, LOGO, STYLE)
    parts = [
        ("image[]", upload(base64.b64decode(url.split(",")[1]))) for url in sources
    ]
    data = image_edits.fields(FormData(parts))
    assert data["images"] == [{"image_url": url} for url in sources]


def test_combined_upload_limit_and_unexpected_file_fields(monkeypatch):
    monkeypatch.setattr(content_files, "BYTES_LIMIT", 12)
    first = upload(b"12345678", "image/png")
    second = upload(b"12345678", "image/png")
    form = FormData([("image", first), ("mask", second)])
    with pytest.raises(content_files.FileProblem, match="image_input_limit"):
        image_edits.fields(form)
    assert second.file.tell() == 0
    unexpected = FormData({"prompt": second})
    with pytest.raises(ValueError):
        image_edits.fields(unexpected)


@pytest.mark.parametrize(
    "params",
    [
        None,
        {"output_format": {"type": "string"}},
        {"output_format": {"type": "enum", "values": ["tiff"]}},
        {"input_references": {"type": "enum"}},
        {"input_references": {"type": "range", "min": 2, "max": 1}},
        {
            "input_references": {
                "type": "range",
                "min": 0,
                "max": 1,
                "min_edge": 20,
                "max_pixels": 16,
            }
        },
    ],
)
def test_incompatible_image_presets_are_not_advertised(params):
    assert openrouter_images.capability({**ROW, "supported_parameters": params}) is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"status": "incomplete"}, "image_generation_incomplete"),
        ({"status": "failed"}, "invalid_provider_response"),
        ({"status": "completed", "output": [None]}, "invalid_provider_response"),
        (
            {
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "refusal"}]}],
            },
            "image_generation_refused",
        ),
        ({"status": "completed", "output": []}, "image_output_missing"),
    ],
)
def test_image_tool_failure_causes_survive_translation(body, code):
    with pytest.raises(content_files.FileProblem, match=code):
        openai_images.tool_result(body)


async def test_error_payload_is_never_published_as_an_image():
    with pytest.raises(content_files.FileProblem, match="invalid_provider_response"):
        await image_generation.checked_result(
            {"error": "private"}, {}, via_tool=False, preserve=None
        )


def test_image_helpers_reject_non_image_requests_and_unknown_parts_or_settings():
    with pytest.raises(ValueError, match="Expected image output"):
        image_inputs.require_layout({"modalities": ["text"]})
    with pytest.raises(ValueError, match="Unexpected image input"):
        image_inputs.prompt_and_urls({"messages": [{"content": [{"type": "audio"}]}]})
    with pytest.raises(ValueError, match="Unsupported image settings"):
        image_inputs.chat_request({"image": {"unsupported": True}})
    with pytest.raises(
        content_files.FileProblem, match="image_preservation_requires_mask"
    ):
        content_files._preserved_source({}, {}, [], None)


@pytest.mark.parametrize(
    ("prompt", "budget", "reason"),
    [
        ("go", 9, "invalid_token_limit"),
        (" ", 10, "image_instruction_required"),
        ("x" * (image_inputs.MAX_PROMPT + 1), 10, "image_prompt_too_long"),
        ("x" * image_inputs.MAX_PROMPT, 10, None),
    ],
    ids=["budget", "blank", "too-long", "maximum"],
)
def test_native_image_prompt_and_generation_limits(prompt, budget, reason):
    request = {"messages": [{"role": "user", "content": prompt}]}
    assert (
        image_inputs.unsupported_native(request, min_tokens=10, max_tokens=budget)
        == reason
    )


@pytest.mark.parametrize("payload", [None, "café", "", "====", "AA==="])
def test_empty_or_invalid_base64_is_not_a_file(payload):
    with pytest.raises(content_files.FileProblem, match="invalid_attachment"):
        content_files.size_of(payload)


def test_image_catalog_limits_output_to_formats_the_gateway_can_validate():
    params = {"output_format": {"type": "enum", "values": ["svg", "tiff", "svg"]}}
    caps = openrouter_images.capability({**ROW, "supported_parameters": params})
    assert caps.image_output_formats == ("svg",)
    assert caps.inputs == ("text",)


def test_unrecognized_image_bytes_without_content_type_are_rejected():
    form = FormData({"image": upload(b"not an image")})
    with pytest.raises(content_files.FileProblem, match="invalid_image_input"):
        image_edits.fields(form)


@pytest.mark.parametrize(
    ("inputs", "outputs"), [(["image"], ["image"]), (["text"], ["text"])]
)
def test_native_image_catalog_requires_text_input_and_image_output(inputs, outputs):
    architecture = {"input_modalities": inputs, "output_modalities": outputs}
    assert openrouter_images.capability({**ROW, "architecture": architecture}) is None
