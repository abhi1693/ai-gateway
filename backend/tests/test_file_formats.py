"""Exercise parser boundaries with small in-memory fixtures, alongside worker isolation tests."""

import base64
import csv
import io
import json
import runpy
import zipfile
from unittest.mock import Mock

import pytest
from media import file_worker as worker
from PIL import Image
from test_file_worker import mp4_box, video_track


def encoded(raw):
    return base64.b64encode(raw).decode("ascii")


def invoke(monkeypatch, *, script=False, **request):
    # Resource limits apply to the child process only. Never lower pytest's limits.
    output = io.StringIO()
    limits = Mock()
    with monkeypatch.context() as patch:
        patch.setattr(worker.resource, "setrlimit", limits)
        patch.setattr(worker.sys, "stdin", io.StringIO(json.dumps(request)))
        patch.setattr(worker.sys, "stdout", output)
        if script:
            runpy.run_path(worker.__file__, run_name="__main__")
        else:
            worker.main()
    limits.assert_any_call(worker.resource.RLIMIT_FSIZE, (0, 0))
    return json.loads(output.getvalue())


@pytest.mark.parametrize("ext", ["txt", "md", "docx", "pdf"])
def test_unicode_document_round_trip(monkeypatch, ext):
    text = "# Résumé\n\n- **First** item\n- Second item\n\nA & B"
    result = invoke(monkeypatch, script=True, op="export", format=ext, text=text)
    extracted = invoke(monkeypatch, op="extract", files=[[ext, result["data"]]])
    [body] = extracted["parts"]
    assert "Résumé" in body
    assert "A & B" in body
    assert body.index("First") < body.index("Second")


@pytest.mark.parametrize("ext", ["csv", "tsv", "xlsx"])
def test_tabular_export_preserves_column_order_and_missing_values(ext):
    rows = [
        {"city": "New York", "amount": 25},
        {"city": "=SUM(A1)", "note": ["a", "b"]},
    ]
    raw = worker.export(ext, json.dumps(rows))
    table = worker.extract(ext, encoded(raw)).removeprefix("Sheet: Results\n")
    reader = csv.reader(io.StringIO(table), delimiter="\t" if ext == "tsv" else ",")
    assert list(reader) == [
        ["city", "amount", "note"],
        ["New York", "25", ""],
        ["=SUM(A1)" if ext == "xlsx" else "'=SUM(A1)", "", '["a", "b"]'],
    ]


def test_table_input_and_json_fences():
    assert worker.table("Intro\n|Key|Value|\n|---|---|\n|a|b|\nFooter") == [
        ["Key", "Value"],
        ["a", "b"],
    ]
    assert worker.table("foo;bar\n1;2") == [["foo", "bar"], ["1", "2"]]
    assert worker.table('{"columns":["a","b"],"rows":[[1,2]]}') == [["a", "b"], [1, 2]]
    raw = worker.export("json", '```json\n{"k": 1}\n```')
    assert json.loads(worker.extract("json", encoded(raw))) == {"k": 1}
    with pytest.raises(worker.Invalid, match="invalid_json_output"):
        worker.export("json", '{"bad": NaN}')


@pytest.mark.parametrize(
    "text,code",
    [
        ("   ", "document_no_text"),
        ("a\x00b", "invalid_file"),
        ("é" * (worker.MAX_TEXT // 2 + 1), "document_too_large"),
    ],
)
def test_text_limits_are_in_bytes(text, code):
    with pytest.raises(worker.Invalid, match=code):
        worker.text_limit(text)


def test_batch_limit_and_private_errors(monkeypatch):
    block = ["txt", encoded(b"x" * (worker.MAX_TEXT // 2))]
    result = invoke(
        monkeypatch, op="extract", files=[block, block, ["txt", encoded(b"x")]]
    )
    assert result == {"error": "document_too_large"}
    assert invoke(
        monkeypatch, op="extract", files=[["json", encoded(b"private document")]]
    ) == {"error": "invalid_file"}


@pytest.mark.parametrize(
    "name,content",
    [
        ("word/embeddings/object.bin", b""),
        ("word/document.xml", b"<!DOCTYPE document>"),
        (
            "word/_rels/document.xml.rels",
            b'<Relationships><Relationship TargetMode="External" Type="template"/></Relationships>',
        ),
        ("[Content_Types].xml", b"macroEnabled"),
    ],
)
def test_unsupported_office_parts_rejected_before_extraction(name, content):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(name, content)
    archive_data = stream.getvalue()
    with pytest.raises(worker.Invalid, match="unsafe_document"):
        worker.check_office(archive_data)


def png(color, size=(3, 3), center=None):
    pic = Image.new("RGBA", size, color)
    if center:
        pic.putpixel((1, 1), center)
    stream = io.BytesIO()
    pic.save(stream, format="PNG")
    return encoded(stream.getvalue())


def test_preserve_only_masked_edit(monkeypatch):
    source = png("white")
    mask = png("black", center=(0, 0, 0, 0))
    inputs = invoke(
        monkeypatch,
        op="check_image_inputs",
        files=[["png", source]],
        mask=["png", mask],
        preserve=True,
    )
    assert inputs == {
        "parts": [None],
        "dimensions": [[3, 3]],
        "source_size": "3x3",
        "source_opaque": True,
    }
    result = invoke(
        monkeypatch,
        op="check_image",
        data=png((255, 0, 0, 128)),
        size="3x3",
        preserve=[source, mask],
    )
    with Image.open(io.BytesIO(base64.b64decode(result["data"]))) as edited:
        assert edited.getpixel((0, 0)) == (255, 255, 255, 255)
        assert edited.getpixel((1, 1)) == (255, 127, 127, 255)


@pytest.mark.parametrize(
    "size,error", [((3, 3), "invalid_image_mask"), ((2, 2), "image_mask_size_mismatch")]
)
def test_mask_must_match_and_have_transparency(size, error):
    source = png("white")
    mask = png("black", size)
    with pytest.raises(worker.Invalid, match=error):
        worker.check_image_inputs([("png", source)], ("png", mask), True)


def test_svg_dimensions_and_paint(monkeypatch):
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90"><rect fill="url(#paint)"/></svg>'
    request = {
        "op": "check_image",
        "expected": "svg",
        "size": "160x90",
        "data": encoded(svg.encode()),
    }
    assert invoke(monkeypatch, **request, ratio="16:9") == {"ok": True, "ext": "svg"}
    assert invoke(monkeypatch, **request, ratio="1:1") == {
        "error": "image_ratio_mismatch"
    }
    invalid_svg = svg.replace("url(#paint)", "url(other)").encode()
    with pytest.raises(worker.Invalid, match="invalid_provider_file"):
        worker.check_svg(invalid_svg)


def test_video_track_size_and_format(monkeypatch):
    raw = (
        mp4_box(b"ftyp", bytes(8))
        + mp4_box(b"moov", video_track())
        + mp4_box(b"mdat", bytes(8))
    )
    assert worker.extract("mp4", encoded(raw)) is None
    assert invoke(
        monkeypatch,
        op="check_video",
        data=encoded(raw),
        options={"duration": 2, "aspect_ratio": "16:9"},
    ) == {"ok": True}
    with pytest.raises(worker.Invalid, match="video_format_mismatch"):
        worker.check_video(raw, animation={"duration": 4})
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.check_video(raw[:-1], animation={})


@pytest.mark.parametrize("raw", [b"ID3", b"ID3" + bytes(7), b"\xff\xfb\x90\x00"])
def test_incomplete_audio_headers_do_not_pass_as_files(raw):
    data = encoded(raw)
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.extract("mp3", data)


@pytest.mark.parametrize("ext", ["JPEG", "WEBP", "GIF"])
def test_provider_raster_size_and_format(monkeypatch, ext):
    output = io.BytesIO()
    Image.new("RGB", (4, 3), "red").save(output, format=ext)
    options = {"expected": "gif"} if ext == "GIF" else {}
    request = {"op": "check_image", "data": encoded(output.getvalue()), **options}
    result = invoke(monkeypatch, **request, size="4x3")
    assert result == {"ext": "jpg" if ext == "JPEG" else ext.lower(), "ok": True}
    assert invoke(monkeypatch, **request, size="3x4") == {
        "error": "image_size_mismatch"
    }


def test_animated_gif_is_valid_output_but_not_a_still_source():
    output = io.BytesIO()
    frames = [Image.new("RGB", (4, 3), color) for color in ("red", "blue")]
    frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:])
    data = encoded(output.getvalue())
    assert worker.extract("gif", data) is None
    with pytest.raises(worker.Invalid, match="invalid_image_input"):
        worker.check_image_inputs([("gif", data)], None, False)


@pytest.mark.parametrize(
    "body",
    [
        '<svg width="1" height="1"/>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="0px" height="2px"/>',
        '<svg xmlns="http://www.w3.org/2000/svg"><image/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><rect unknown="1"/></svg>',
        "<?other?><svg/>",
    ],
)
def test_svg_rejects_invalid_geometry_and_unsupported_nodes(body):
    invalid_svg = body.encode()
    with pytest.raises(worker.Invalid, match="invalid_provider_file"):
        worker.check_svg(invalid_svg)


def test_spreadsheet_limits_and_hidden_sheets(monkeypatch):
    from openpyxl import Workbook

    book = Workbook()
    book.active.append([None, None])
    book.active.append(["visible"])
    book.create_sheet("Hidden").sheet_state = "hidden"
    book["Hidden"].append(["private"])
    buf = io.BytesIO()
    book.save(buf)
    data = encoded(buf.getvalue())
    assert worker.extract("xlsx", data).strip() == "Sheet: Sheet\nvisible,"
    monkeypatch.setattr(worker, "MAX_COLS", 1)
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.extract("xlsx", data)
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.table('[{"name":"one","value":1}]')
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.table('[["one","two"]]')


def test_image_input_and_mask_error_codes():
    with pytest.raises(worker.Invalid, match="invalid_image_input"):
        worker.check_image_inputs([], None, False)
    with pytest.raises(worker.Invalid, match="invalid_image_input"):
        worker.check_image_inputs([("png", "!")], None, False)
    source = png("red")
    with pytest.raises(worker.Invalid, match="invalid_image_mask"):
        worker.check_image_inputs([("png", source)], ("png", "!"), False)
    red_pixels = base64.b64decode(png("red", (2, 2)))
    preserved = (png("white"), png("black"))
    with pytest.raises(worker.Invalid, match="image_size_mismatch"):
        worker.preserve_pixels(red_pixels, preserved)


@pytest.mark.parametrize("sizes", [(2, 6), (8, 0), (2, 7), (2,)])
def test_variable_frame_sizes_match_payload_and_frame_count(sizes):
    track = video_track(frame_sizes=sizes)
    raw = (
        mp4_box(b"ftyp", bytes(8))
        + mp4_box(b"moov", track)
        + mp4_box(b"mdat", bytes(8))
    )
    if sizes == (2, 6):
        worker.check_video(raw, animation={})
        with pytest.raises(worker.Invalid, match="video_format_mismatch"):
            worker.check_video(raw, animation={"aspect_ratio": "1:1"})
    else:
        with pytest.raises(worker.Invalid, match="invalid_file"):
            worker.check_video(raw, animation={})


def test_existing_audio_fixtures_and_truncated_wav():
    from test_speech import MP3, wav

    raw = wav()
    assert worker.extract("wav", encoded(raw)) is None
    assert worker.extract("mp3", encoded(MP3)) is None
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.check_audio(raw[:-2], "wav")


def test_office_archive_limits_and_manifest():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("word/document.xml", b"<document/>")
    missing_manifest = buf.getvalue()
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.check_office(missing_manifest)
    with zipfile.ZipFile(buf, "a") as archive:
        for index in range(1024):
            archive.writestr(f"part{index}", b"")
    oversized_archive = buf.getvalue()
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.check_office(oversized_archive)


def test_workbook_limits_and_whitespace(monkeypatch):
    from openpyxl import Workbook

    assert worker.table("one\ntwo") == [["one"], ["two"]]
    assert worker.table('{"label":"item"}') == [["label"], ["item"]]
    assert list(worker.inline("before **bold** after")) == [
        ("before ", False),
        ("bold", True),
        (" after", False),
    ]
    oversized_cell = json.dumps([["x" * 32768]])
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.export("xlsx", oversized_cell)
    book = Workbook()
    for _ in range(32):
        book.create_sheet()
    buf = io.BytesIO()
    book.save(buf)
    oversized_workbook = buf.getvalue()
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.workbook_text(oversized_workbook)
    monkeypatch.setattr(worker, "MAX_CELLS", 1)
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker._write_sheet(io.StringIO(), "Results", [(None,), ("a",)], 0)


def test_pdf_page_and_text_limits(monkeypatch):
    raw = worker.export("pdf", "One page")
    with monkeypatch.context() as patch:
        patch.setattr(worker, "MAX_TEXT", 2)
        with pytest.raises(worker.Invalid, match="document_too_large"):
            worker.pdf_text(raw)
    monkeypatch.setattr(worker, "MAX_PAGES", 0)
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.pdf_text(raw)
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.export("pdf", "Second document")


def test_encrypted_pdf_is_rejected():
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.encrypt("fixture")
    out = io.BytesIO()
    writer.write(out)
    encrypted_pdf = out.getvalue()
    with pytest.raises(worker.Invalid, match="document_encrypted"):
        worker.pdf_text(encrypted_pdf)


def test_raster_limits_apply_before_decoding():
    pic = Mock(width=8192, height=8192, n_frames=1)
    with pytest.raises(worker.Invalid, match="image_pixels_exceeded"):
        worker._verify_image(pic, None, True)
    pic.width = pic.height = 1024
    pic.n_frames = 129
    with pytest.raises(worker.Invalid, match="file_too_large"):
        worker._verify_image(pic, None, False)
    with pytest.raises(worker.Invalid, match="file_too_large"):
        worker._load_gif(pic, 65)
    pic.verify.assert_not_called()
    pic.seek.assert_not_called()


def test_worker_dispatch_errors(monkeypatch):
    assert invoke(monkeypatch, op="unknown") == {"error": "invalid_file"}
    assert invoke(monkeypatch, op="check_image", data="", size="auto") == {
        "error": "invalid_provider_file"
    }
    assert invoke(monkeypatch, op="export", format="unsupported", text="note") == {
        "error": "unsupported_output_format"
    }
    assert invoke(
        monkeypatch,
        op="check_image",
        expected="svg",
        size="1x2",
        data=encoded(b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>'),
    ) == {"error": "image_size_mismatch"}
    monkeypatch.setattr(
        worker, "export", Mock(side_effect=[bytes(5 * 1024**2 + 1), MemoryError()])
    )
    for _ in range(2):
        assert invoke(monkeypatch, op="export", format="txt", text="private") == {
            "error": "document_too_large"
        }


def test_mp4_extended_box_and_missing_track():
    header = (1).to_bytes(4, "big") + b"free" + (16).to_bytes(8, "big")
    assert list(worker.mp4_boxes(header, 0, len(header))) == [(b"free", 16, 16)]
    invalid_boxes = worker.mp4_boxes(b"short", 0, 5)
    with pytest.raises(worker.Invalid, match="invalid_file"):
        list(invalid_boxes)
    raw = mp4_box(b"ftyp", bytes(8)) + mp4_box(b"moov", header) + mp4_box(b"mdat", b"x")
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.check_video(raw)


@pytest.mark.parametrize(
    "tag,offset,replacement",
    [
        (b"mdhd", 0, b"\x02"),
        (b"mdhd", 12, bytes(4)),
        (b"avcC", 0, b"\x00"),
        (b"stbl", -4, b"free"),
    ],
)
def test_invalid_animation_track_metadata(tag, offset, replacement):
    track = bytearray(video_track())
    start = track.index(tag) + 4 + offset
    track[start : start + len(replacement)] = replacement
    raw = (
        mp4_box(b"ftyp", bytes(8))
        + mp4_box(b"moov", track)
        + mp4_box(b"mdat", bytes(8))
    )
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.check_video(raw, animation={})


def test_oversized_office_member():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", bytes(12 * 1024**2 + 1))
    oversized_office = buf.getvalue()
    with pytest.raises(worker.Invalid, match="document_too_large"):
        worker.check_office(oversized_office)


def test_animation_rejects_duplicate_and_truncated_track_fields():
    track = video_track()
    video = mp4_box(b"ftyp", bytes(8)) + mp4_box(b"mdat", bytes(8))
    duplicate_track = video + mp4_box(b"moov", track * 2)
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.check_video(duplicate_track, animation={})
    short = mp4_box(b"mdhd", bytes(2))
    short_length = len(short)
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.check_animation(short, 0, short_length, {})


def test_unsupported_preservation_and_large_encoded_result(monkeypatch):
    output = io.BytesIO()
    Image.new("RGB", (3, 3), "red").save(output, format="JPEG")
    unsupported_image = output.getvalue()
    with pytest.raises(worker.Invalid, match="image_preservation_unsupported"):
        worker.check_image(unsupported_image, "jpg", preserve=True)
    source = png("white")
    mask = png("black")

    def oversized(image, stream, **kwargs):
        stream.seek(6 * 1024**2 + 1)

    monkeypatch.setattr(Image.Image, "save", oversized)
    source_pixels = base64.b64decode(source)
    with pytest.raises(worker.Invalid, match="image_preservation_failed"):
        worker.preserve_pixels(source_pixels, (source, mask))


def test_spreadsheet_cells_must_be_serializable():
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.cell_value(object())
