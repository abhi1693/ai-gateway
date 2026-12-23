"""Exercise document formats across the isolated worker boundary."""

import csv
import io

import pytest
from content_files import FileProblem, worker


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
