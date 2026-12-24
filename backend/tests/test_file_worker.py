"""Exercise document formats across the isolated worker boundary."""

import base64
import csv
import io

import pytest
from media.content_files import FileProblem, worker


async def round_trip(ext: str, text: str) -> str:
    document = await worker({"op": "export", "format": ext, "text": text})
    result = await worker({"op": "extract", "files": [[ext, document["data"]]]})
    return result["parts"][0]


@pytest.mark.parametrize("ext", ["pdf", "docx", "md", "txt"])
async def test_document_text_survives_export(ext: str) -> None:
    text = await round_trip(ext, "# Summary\n\nRevenue & **expenses**")
    assert "Summary" in text
    assert "Revenue &" in text
    assert "expenses" in text


@pytest.mark.parametrize("ext", ["csv", "tsv", "xlsx"])
async def test_spreadsheet_preserves_nested_data_and_literal_formulas(ext: str) -> None:
    text = await round_trip(ext, '[{"name":"=2+2","count":42,"tags":["café"]}]')
    if ext == "xlsx":
        text = text.removeprefix("Sheet: Results\n")
    rows = list(csv.reader(io.StringIO(text), delimiter="\t" if ext == "tsv" else ","))
    literal = "=2+2" if ext == "xlsx" else "'=2+2"
    assert rows == [["name", "count", "tags"], [literal, "42", '["café"]']]


async def test_empty_image_batch_is_rejected() -> None:
    with pytest.raises(FileProblem, match="^invalid_image_input$"):
        await worker({"op": "check_image_inputs", "files": []})


@pytest.mark.parametrize(
    "source,expected",
    [
        ('{"headers":["a","b"],"rows":[[1,2]]}', [["a", "b"], ["1", "2"]]),
        ('{"columns":["a"],"rows":[]}', [["a"]]),
        ("Summary\n| a | b |\n|---|---|\n| 1 | 2 |\nEnd", [["a", "b"], ["1", "2"]]),
        ("a;b\n1;2", [["a", "b"], ["1", "2"]]),
    ],
)
async def test_table_formats(source, expected):
    text = await round_trip("csv", source)
    assert list(csv.reader(io.StringIO(text))) == expected


async def test_workbook_cell_limit_spans_visible_sheets():
    from openpyxl import Workbook

    book = Workbook(write_only=True)
    for title in ("First", "Second"):
        sheet = book.create_sheet(title)
        for _ in range(126):
            sheet.append([1] * 200)
    output = io.BytesIO()
    book.save(output)
    encoded = base64.b64encode(output.getvalue()).decode()
    with pytest.raises(FileProblem, match="^document_too_large$"):
        await worker({"op": "extract", "files": [["xlsx", encoded]]})


def mp4_box(tag, payload):
    return (8 + len(payload)).to_bytes(4, "big") + tag + payload


def video_track(*, frame_sizes=None):
    timing = bytes(12) + (1000).to_bytes(4, "big") + (2000).to_bytes(4, "big")
    fixed = 4 if frame_sizes is None else 0
    sizes = bytes(4) + fixed.to_bytes(4, "big") + (2).to_bytes(4, "big")
    if frame_sizes is not None:
        sizes += b"".join(size.to_bytes(4, "big") for size in frame_sizes)
    dimensions = (160).to_bytes(2, "big") + (90).to_bytes(2, "big")
    codec = bytes(24) + dimensions + bytes(50) + mp4_box(b"avcC", b"\x01" + bytes(6))
    description = bytes(8) + mp4_box(b"avc1", codec)
    samples = mp4_box(b"stsz", sizes) + mp4_box(b"stsd", description)
    media = mp4_box(b"hdlr", bytes(8) + b"vide") + mp4_box(b"mdhd", timing)
    media += mp4_box(b"minf", mp4_box(b"stbl", samples))
    return mp4_box(b"trak", mp4_box(b"mdia", media))


@pytest.mark.parametrize(
    "tracks,size,duration,error",
    [
        (1, 8, 2, None),
        (2, 8, 2, "invalid_file"),
        (1, 7, 2, "invalid_file"),
        (1, 8, 3, "video_format_mismatch"),
    ],
)
async def test_animation_metadata(tracks, size, duration, error):
    raw = mp4_box(b"ftyp", bytes(8)) + mp4_box(b"moov", video_track() * tracks)
    raw += mp4_box(b"mdat", bytes(size))
    request = {
        "op": "check_video",
        "data": base64.b64encode(raw).decode(),
        "options": {"duration": duration, "aspect_ratio": "16:9"},
    }
    if error:
        with pytest.raises(FileProblem, match=f"^{error}$"):
            await worker(request)
    else:
        assert await worker(request) == {"ok": True}
