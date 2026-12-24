"""Exercise parser boundaries with small in-memory fixtures, alongside worker isolation tests."""

import base64
import csv
import io
import json
import zipfile
from unittest.mock import Mock

import file_worker as worker
import pytest
from PIL import Image
from test_file_worker import mp4_box, video_track


def encoded(raw):
    return base64.b64encode(raw).decode("ascii")


def invoke(monkeypatch, **request):
    # Resource limits apply to the child process only. Never lower pytest's limits.
    output = io.StringIO()
    limits = Mock()
    with monkeypatch.context() as patch:
        patch.setattr(worker.resource, "setrlimit", limits)
        patch.setattr(worker.sys, "stdin", io.StringIO(json.dumps(request)))
        patch.setattr(worker.sys, "stdout", output)
        worker.main()
    limits.assert_any_call(worker.resource.RLIMIT_FSIZE, (0, 0))
    return json.loads(output.getvalue())


@pytest.mark.parametrize("ext", ["txt", "md", "docx", "pdf"])
def test_unicode_document_round_trip(monkeypatch, ext):
    text = "# Résumé\n\n- **First** item\n- Second item\n\nA & B"
    result = invoke(monkeypatch, op="export", format=ext, text=text)
    extracted = invoke(monkeypatch, op="extract", files=[[ext, result["data"]]])
    [body] = extracted["parts"]
    assert "Résumé" in body and "A & B" in body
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
    with pytest.raises(worker.Invalid, match="unsafe_document"):
        worker.check_office(stream.getvalue())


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
    with pytest.raises(worker.Invalid, match=error):
        worker.check_image_inputs(
            [("png", png("white"))], ("png", png("black", size)), True
        )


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
    with pytest.raises(worker.Invalid, match="invalid_provider_file"):
        worker.check_svg(svg.replace("url(#paint)", "url(other)").encode())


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
    with pytest.raises(worker.Invalid, match="invalid_file"):
        worker.extract("mp3", encoded(raw))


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
    with pytest.raises(worker.Invalid, match="invalid_provider_file"):
        worker.check_svg(body.encode())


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
    with pytest.raises(worker.Invalid, match="invalid_image_mask"):
        worker.check_image_inputs([("png", png("red"))], ("png", "!"), False)
    with pytest.raises(worker.Invalid, match="image_size_mismatch"):
        worker.preserve_pixels(
            base64.b64decode(png("red", (2, 2))), (png("white"), png("black"))
        )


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
