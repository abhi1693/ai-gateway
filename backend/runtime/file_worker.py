"""Untrusted document processing. Run with python -I, no credentials or file paths.

The router supplies bounded inputs on stdin. Only text, validated media flags or a
newly constructed document leave the child. Never run macros or external links.
"""

import base64
import csv
import io
import json
import re
import resource
import sys
import zipfile
from collections.abc import Iterable, Iterator, Sequence
from typing import TYPE_CHECKING, NotRequired, TypedDict
from xml.sax.saxutils import escape

if TYPE_CHECKING:
    from PIL import Image
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import SimpleDocTemplate
    from reportlab.platypus.flowables import Flowable

type Dimensions = tuple[int, int]
type Bounds = tuple[int, int]
type Cell = str | int | float | bool | None
type Rows = list[list[Cell]]


class AnimationOptions(TypedDict, total=False):
    duration: float
    aspect_ratio: str


class ImageInputs(TypedDict):
    parts: list[None]
    source_size: str
    source_opaque: bool
    dimensions: list[Dimensions]


class ImageRequest(TypedDict):
    data: str
    size: str
    expected: NotRequired[str]
    ratio: NotRequired[str]
    preserve: NotRequired[tuple[str, str]]


class ImageResult(TypedDict):
    ok: bool
    ext: str
    data: NotRequired[str]


MAX_TEXT = 512 * 1024
MAX_CELLS = 50000
MAX_PAGES = 100
MAX_ROWS = 10000
MAX_COLS = 200


class Invalid(ValueError):
    pass


def text_limit(text: str) -> str:
    if len(text.encode()) > MAX_TEXT:
        raise Invalid("document_too_large")
    if any(ord(c) < 32 and c not in "\t\n\r" for c in text):
        raise Invalid("invalid_file")
    if not text.strip():
        raise Invalid("document_no_text")
    return text


def _check_member(item: zipfile.ZipInfo, seen: set[str]) -> None:
    name = item.filename
    if (
        name in seen
        or ".." in name.split("/")
        or name.startswith("/")
        or "\\" in name
        or item.flag_bits & 1
        or item.compress_type not in (0, 8)
        or any(
            p in name.lower()
            for p in (
                "vbaproject",
                "activex/",
                "embeddings/",
                "externallinks/",
                "macrosheets/",
            )
        )
    ):
        raise Invalid("unsafe_document")


def _check_xml(name: str, document: bytes) -> None:
    from defusedxml import ElementTree as XML

    if name == "[Content_Types].xml" and b"macroEnabled" in document:
        raise Invalid("unsafe_document")
    if name.endswith(".rels"):
        # A hyperlink is inert. Do not resolve remote templates, images or sheets.
        for link in XML.fromstring(document, forbid_dtd=True):
            if link.get("TargetMode") == "External" and not link.get(
                "Type", ""
            ).endswith("/hyperlink"):
                raise Invalid("unsafe_document")
    elif b"<!DOCTYPE" in document or b"<!ENTITY" in document:
        raise Invalid("unsafe_document")


def check_office(raw: bytes) -> None:
    # Check before any office library sees the archive. Never extract its paths.
    seen: set[str] = set()
    total = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if len(archive.infolist()) > 1024:
            raise Invalid("document_too_large")
        for item in archive.infolist():
            name = item.filename
            total += item.file_size
            if total > 24 * 1024**2 or item.file_size > 12 * 1024**2:
                raise Invalid("document_too_large")
            _check_member(item, seen)
            seen.add(name)
            if name.endswith((".rels", ".xml")):
                document = archive.read(item)
                _check_xml(name, document)
        if "[Content_Types].xml" not in seen:
            raise Invalid("invalid_file")


def word_text(raw: bytes) -> str:
    from defusedxml import ElementTree as XML

    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        body = XML.fromstring(archive.read("word/document.xml"), forbid_dtd=True)
    tags = {"t": "", "tab": "\t", "br": "\n", "p": "\n"}
    lines = []
    for node in body.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag in tags:
            lines.append((node.text or "") if tag == "t" else tags[tag])
    return "".join(lines).strip()


def _write_sheet(
    output: io.StringIO, title: str, rows: Iterable[Sequence[object]], cells: int
) -> int:
    writer = csv.writer(output, lineterminator="\n")
    started = False
    for index, row in enumerate(rows):
        cells += len(row)
        if (
            cells > MAX_CELLS
            or index >= MAX_ROWS
            or len(row) > MAX_COLS
            or output.tell() > MAX_TEXT
        ):
            raise Invalid("document_too_large")
        if not any(value is not None for value in row):
            continue
        if not started:
            output.write(f"Sheet: {title}\n")
            started = True
        writer.writerow(row)
    return cells


def workbook_text(raw: bytes) -> str:
    from openpyxl import load_workbook

    book = load_workbook(
        io.BytesIO(raw), read_only=True, data_only=True, keep_links=False
    )
    output = io.StringIO()
    cells = 0
    try:
        if len(book.worksheets) > 32:
            raise Invalid("document_too_large")
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLS:
                raise Invalid("document_too_large")
            cells = _write_sheet(
                output, sheet.title, sheet.iter_rows(values_only=True), cells
            )
    finally:
        book.close()
    return output.getvalue()


def pdf_text(raw: bytes) -> str:
    from pypdf import PdfReader

    pdf = PdfReader(io.BytesIO(raw), strict=True)
    if pdf.is_encrypted:
        raise Invalid("document_encrypted")
    if len(pdf.pages) > MAX_PAGES:
        raise Invalid("document_too_large")
    result = []
    size = 0
    for page in pdf.pages:
        text = page.extract_text()
        size += len(text)
        if size > MAX_TEXT:
            raise Invalid("document_too_large")
        result.append(text)
    return "\n\n".join(result)


SVG_TAGS = frozenset(
    """svg g title desc defs path rect circle ellipse line polyline polygon text tspan
    linearGradient radialGradient stop clipPath""".split()  # noqa: SIM905
)
SVG_ATTRIBUTES = frozenset(
    """id viewBox width height preserveAspectRatio x y x1 y1 x2 y2 cx cy r rx ry fx fy d points
    fill stroke fill-rule clip-rule clip-path stroke-width stroke-linecap stroke-linejoin
    stroke-miterlimit stroke-dasharray stroke-dashoffset transform opacity fill-opacity
    stroke-opacity offset stop-color stop-opacity gradientUnits gradientTransform font-family
    font-size font-weight text-anchor dominant-baseline dx dy""".split()  # noqa: SIM905
)


def _check_svg_attributes(attributes: dict[str, str]) -> None:
    for key, value in attributes.items():
        if key not in SVG_ATTRIBUTES or not re.fullmatch(
            r"[a-zA-Z0-9#.,+%()_\s-]*", value
        ):
            raise Invalid("invalid_provider_file")
        if "url" in value.lower() and not re.fullmatch(r"url\(#[\w-]+\)", value):
            raise Invalid("invalid_provider_file")


def check_svg(raw: bytes) -> tuple[float, float]:
    """Accept static SVG geometry only. Preserve the original verified UTF-8 bytes."""
    from defusedxml.ElementTree import fromstring

    text = raw.decode("utf-8-sig")
    text = re.sub(
        r'^<\?xml\s+version=["\']1\.0["\'](?:\s+encoding=["\']utf-8["\'])?\s*\?>',
        "",
        text,
        flags=re.IGNORECASE,
    )
    if "<?" in text:
        raise Invalid("invalid_provider_file")
    root = fromstring(text, forbid_dtd=True)
    ns = "{http://www.w3.org/2000/svg}"
    if root.tag != ns + "svg":
        raise Invalid("invalid_provider_file")
    for index, node in enumerate(root.iter()):
        if (
            index > 50000
            or not node.tag.startswith(ns)
            or node.tag[len(ns) :] not in SVG_TAGS
        ):
            raise Invalid("invalid_provider_file")
        _check_svg_attributes(node.attrib)
    if (
        "width" in root.attrib
        and "height" in root.attrib
        and "%" not in root.attrib["width"] + root.attrib["height"]
    ):
        dims = [root.attrib[k].removesuffix("px") for k in ("width", "height")]
    else:
        _, _, *dims = root.get("viewBox", "").replace(",", " ").split()
    width, height = map(float, dims)
    if not (0 < width <= 32768 and 0 < height <= 32768):
        raise Invalid("invalid_provider_file")
    return width, height


def _load_gif(pic: "Image.Image", frames: int) -> None:
    if frames * pic.width * pic.height > 64 * 1024**2:
        raise Invalid("file_too_large")
    for frame in range(1, frames):
        pic.seek(frame)
        pic.load()


def _check_mask(pic: "Image.Image", mask_for: Dimensions) -> None:
    if pic.size != mask_for:
        raise Invalid("image_mask_size_mismatch")
    if "A" not in pic.getbands() or pic.getchannel("A").getextrema()[0] != 0:
        raise Invalid("invalid_image_mask")


def _verify_image(pic: "Image.Image", size: str | None, still: bool) -> int:
    if pic.width * pic.height > 32 * 1024**2:
        raise Invalid("image_pixels_exceeded" if still else "file_too_large")
    frames: int = getattr(pic, "n_frames", 1)
    if frames > 128:
        raise Invalid("file_too_large")
    if still and frames != 1:
        raise Invalid("invalid_image_input")
    if size and size != "auto" and size != f"{pic.width}x{pic.height}":
        raise Invalid("image_size_mismatch")
    pic.verify()
    return frames


def check_image(
    raw: bytes,
    ext: str,
    *,
    size: str | None = None,
    still: bool = False,
    mask_for: Dimensions | None = None,
    preserve: bool = False,
) -> tuple[Dimensions, bool]:
    from PIL import Image

    formats = {"png": "PNG", "jpg": "JPEG", "gif": "GIF", "webp": "WEBP"}
    with Image.open(io.BytesIO(raw), formats=[formats[ext]]) as pic:
        frames = _verify_image(pic, size, still)
    # In particular JPEG verify() alone need not read a single scan line.
    with Image.open(io.BytesIO(raw), formats=[formats[ext]]) as pic:
        pic.load()
        if ext == "gif" and not still:
            _load_gif(pic, frames)
        if preserve and (
            ext != "png" or raw[24] != 8 or pic.getexif().get(274, 1) != 1
        ):
            raise Invalid("image_preservation_unsupported")
        if mask_for:
            _check_mask(pic, mask_for)
        opaque = False
        if preserve and not mask_for:
            # A PNG can also encode transparency via a palette or tRNS.
            opaque = pic.convert("RGBA").getchannel("A").getextrema() == (255, 255)
        return pic.size, opaque


def check_image_inputs(
    files: Sequence[tuple[str, str]], mask: tuple[str, str] | None, preserve: bool
) -> ImageInputs:
    # Decode every input in the resource-limited process. Never trust MIME or
    # file extensions alone. The mask applies to image 1, never a reference.
    source = None
    source_opaque = False
    sizes = []
    try:
        for ext, content in files:
            raw = base64.b64decode(content, validate=True)
            dimensions, opaque = check_image(
                raw, ext, still=True, preserve=preserve and source is None
            )
            sizes.append(dimensions)
            if source is None:
                source = dimensions
                source_opaque = opaque
    except Invalid:
        raise
    except (OSError, ValueError, SyntaxError, EOFError):
        raise Invalid("invalid_image_input") from None
    if source is None:
        raise Invalid("invalid_image_input")
    if mask:
        try:
            raw = base64.b64decode(mask[1], validate=True)
            check_image(raw, "png", still=True, mask_for=source, preserve=preserve)
        except Invalid as exc:
            if str(exc) in (
                "image_mask_size_mismatch",
                "image_preservation_unsupported",
            ):
                raise
            raise Invalid("invalid_image_mask") from None
        except (OSError, ValueError, SyntaxError, EOFError):
            raise Invalid("invalid_image_mask") from None
    return {
        "parts": [None] * len(files),
        "source_size": f"{source[0]}x{source[1]}",
        "source_opaque": source_opaque,
        "dimensions": sizes,
    }


def preserve_pixels(raw: bytes, preserve: tuple[str, str]) -> str:
    """Use the real provider edit inside the mask and restore the protected pixels."""
    from PIL import Image, ImageChops, ImageFilter, ImageStat

    def read_png(data: bytes, channel: str | None = None) -> Image.Image:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as pic:
            return pic.getchannel(channel) if channel else pic.convert("RGBA")

    source, mask = (base64.b64decode(value, validate=True) for value in preserve)
    original = read_png(source)
    alpha = read_png(mask, "A")
    generated = read_png(raw)
    if original.size != generated.size or alpha.size != original.size:
        raise Invalid("image_size_mismatch")
    # A translucent replacement on a flat, opaque canvas would show through
    # to the page or to the old object. Only use a matte when every protected
    # pixel on the boundary agrees. Otherwise retain the provider's alpha.
    if original.getchannel("A").getextrema() == (255, 255) and generated.getchannel(
        "A"
    ).getextrema() != (255, 255):
        protected = alpha.point([0] * 255 + [255])
        border = ImageChops.subtract(
            protected, protected.filter(ImageFilter.MinFilter(3))
        )
        if border.getbbox():
            colors = ImageStat.Stat(original, mask=border).extrema
            if all(low == high for low, high in colors):
                matte = Image.new(
                    "RGBA", generated.size, tuple(low for low, _ in colors)
                )
                generated = Image.alpha_composite(matte, generated)
    result = Image.composite(original, generated, alpha)
    result.info.clear()
    out = io.BytesIO()
    result.save(out, format="PNG")
    if out.tell() > 6 * 1024**2:
        raise Invalid("image_preservation_failed")
    return base64.b64encode(out.getvalue()).decode("ascii")


def mp4_boxes(raw: bytes, offset: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    while offset < end:
        if offset + 8 > end:
            raise Invalid("invalid_file")
        size = int.from_bytes(raw[offset : offset + 4], "big") or end - offset
        name = raw[offset + 4 : offset + 8]
        header = 8
        if size == 1:
            size = int.from_bytes(raw[offset + 8 : offset + 16], "big")
            header = 16
        if size < header or offset + size > end:
            raise Invalid("invalid_file")
        yield name, offset + header, offset + size
        offset += size


def _check_animation_format(
    scale: int,
    ticks: int,
    frames: int,
    width: int,
    height: int,
    options: AnimationOptions,
) -> None:
    if not (scale and ticks and frames >= 2 and 0 < width * height <= 4096 * 4096):
        raise Invalid("invalid_file")
    if (seconds := options.get("duration")) and abs(ticks / scale - seconds) > 0.1:
        raise Invalid("video_format_mismatch")
    if ratio := options.get("aspect_ratio"):
        x, y = map(int, ratio.split(":"))
        if abs(width * y - height * x) > max(x, y):
            raise Invalid("video_format_mismatch")


def _mp4_box(raw: bytes, bounds: Bounds, tag: bytes, skip: int = 0) -> Bounds:
    start, end = bounds
    for name, a, b in mp4_boxes(raw, start + skip, end):
        if name == tag:
            return a, b
    raise Invalid("invalid_file")


def _mp4_number(raw: bytes, bounds: Bounds, offset: int, length: int = 4) -> int:
    start, end = bounds
    start += offset
    if start + length > end:
        raise Invalid("invalid_file")
    return int.from_bytes(raw[start : start + length], "big")


def check_animation(
    raw: bytes, first: int, last: int, options: AnimationOptions
) -> int:
    """Check the unfragmented AVC track requested from the hosted renderer."""

    track = (first, last)
    timing = _mp4_box(raw, track, b"mdhd")
    version = _mp4_number(raw, timing, 0, 1)
    if version not in (0, 1):
        raise Invalid("invalid_file")
    scale = _mp4_number(raw, timing, 20 if version else 12)
    ticks = _mp4_number(raw, timing, 24 if version else 16, 8 if version else 4)
    samples = _mp4_box(raw, _mp4_box(raw, track, b"minf"), b"stbl")
    sizes = _mp4_box(raw, samples, b"stsz")
    fixed = _mp4_number(raw, sizes, 4)
    frames = _mp4_number(raw, sizes, 8)
    if sizes[1] - sizes[0] != 12 + (0 if fixed else 4 * frames):
        raise Invalid("invalid_file")
    codec = _mp4_box(raw, _mp4_box(raw, samples, b"stsd"), b"avc1", 8)
    avc = _mp4_box(raw, codec, b"avcC", 78)
    if avc[1] - avc[0] < 7 or _mp4_number(raw, avc, 0, 1) != 1:
        raise Invalid("invalid_file")
    width, height = _mp4_number(raw, codec, 24, 2), _mp4_number(raw, codec, 26, 2)
    _check_animation_format(scale, ticks, frames, width, height, options)
    if fixed:
        return fixed * frames
    total = 0
    for i in range(frames):
        size = _mp4_number(raw, sizes, 12 + 4 * i)
        if size == 0:
            raise Invalid("invalid_file")
        total += size
    return total


def _video_tracks(raw: bytes, start: int, end: int) -> Iterator[Bounds]:
    for tag, a, b in mp4_boxes(raw, start, end):
        if tag != b"trak":
            continue
        for name, first, last in mp4_boxes(raw, a, b):
            if name == b"mdia":
                yield from _video_handlers(raw, first, last)


def _video_handlers(raw: bytes, first: int, last: int) -> Iterator[Bounds]:
    for key, p, q in mp4_boxes(raw, first, last):
        if key == b"hdlr" and q >= p + 12 and raw[p + 8 : p + 12] == b"vide":
            yield first, last


def _check_movie(
    raw: bytes,
    start: int,
    end: int,
    animation: AnimationOptions | None,
    video: bool,
    required: int,
) -> tuple[bool, int]:
    for first, last in _video_tracks(raw, start, end):
        if animation is not None:
            if video:
                raise Invalid("invalid_file")
            required = check_animation(raw, first, last, animation)
        video = True
    return video, required


def check_video(raw: bytes, *, animation: AnimationOptions | None = None) -> None:
    # Require an inline video track and media payload, not just an ISO file header.
    ftyp = video = False
    media = required = 0
    for box, a, b in mp4_boxes(raw, 0, len(raw)):
        if box == b"ftyp" and b - a >= 8:
            ftyp = True
        elif box == b"mdat" and b > a:
            media += b - a
        elif box == b"moov":
            video, required = _check_movie(raw, a, b, animation, video, required)
    if not (ftyp and media and video) or required > media:
        raise Invalid("invalid_file")


def _check_mp3(raw: bytes) -> None:
    # Validate an MPEG audio frame after an optional bounded ID3v2 tag.
    start = 0
    if raw.startswith(b"ID3"):
        if len(raw) < 10 or max(raw[6:10]) >= 128:
            raise Invalid("invalid_file")
        start = 10 + sum(n << (7 * i) for i, n in enumerate(reversed(raw[6:10])))
    head = raw[start : start + 4]
    if (
        len(head) != 4
        or head[0] != 255
        or head[1] & 0xE6 != 0xE2
        or head[1] & 0x18 == 8
        or head[2] & 0xF0 in (0, 240)
        or head[2] & 12 == 12
    ):
        raise Invalid("invalid_file")
    mpeg1 = head[1] & 24 == 24
    speeds = (
        (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
        if mpeg1
        else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
    )
    rate = (44100, 48000, 32000)[(head[2] >> 2) & 3] // {24: 1, 16: 2, 0: 4}[
        head[1] & 24
    ]
    length = (144000 if mpeg1 else 72000) * speeds[head[2] >> 4] // rate + (
        (head[2] >> 1) & 1
    )
    if length + start > len(raw):
        raise Invalid("invalid_file")


def check_audio(raw: bytes, ext: str) -> None:
    if ext == "wav":
        import wave

        with wave.open(io.BytesIO(raw)) as audio:
            size = audio.getnchannels() * audio.getsampwidth() * audio.getnframes()
            if (
                size < 1
                or size > len(raw)
                or len(audio.readframes(audio.getnframes())) != size
            ):
                raise Invalid("invalid_file")
    else:
        _check_mp3(raw)


def extract(ext: str, encoded: str) -> str | None:
    raw = base64.b64decode(encoded, validate=True)
    if ext in ("png", "jpg", "gif", "webp"):
        check_image(raw, ext)
        return None
    if ext in ("wav", "mp3"):
        check_audio(raw, ext)
        return None
    if ext == "mp4":
        check_video(raw)
        return None
    if ext in ("docx", "xlsx"):
        check_office(raw)
        return text_limit(word_text(raw) if ext == "docx" else workbook_text(raw))
    if ext == "pdf":
        return text_limit(pdf_text(raw))
    value = text_limit(raw.decode("utf-8-sig"))
    if ext == "json":
        json.loads(value)
    return value


def unfence(value: str) -> str:
    clean = value.strip()
    if clean.startswith("```") and clean.endswith("```") and "\n" in clean:
        return clean.split("\n", 1)[1][:-3].strip()
    return clean


def _text_rows(raw: str) -> list[Sequence[object]]:
    rows: list[Sequence[object]] = []
    lines = raw.splitlines()
    # A Markdown table may be preceded by prose. Only take the table.
    for i, line in enumerate(lines[1:], 1):
        if (
            "|" in line
            and re.fullmatch(r"[\s:|\-]+", line)
            and "-" in line
            and "|" in lines[i - 1]
        ):
            rows.append([v.strip() for v in lines[i - 1].strip().strip("|").split("|")])
            for entry in lines[i + 1 :]:
                if "|" not in entry:
                    break
                rows.append([v.strip() for v in entry.strip().strip("|").split("|")])
            break
    if not rows:
        try:
            dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",\t;")
            rows = list(csv.reader(io.StringIO(raw), dialect, strict=True))
        except csv.Error:
            rows = [[line] for line in lines]
    return rows


def _unwrap_rows(data: object, rows: list[Sequence[object]]) -> object:
    if isinstance(data, dict):
        if isinstance(data.get("rows"), list):
            headers = data.get("headers", data.get("columns"))
            data = data["rows"]
            if isinstance(headers, list) and all(isinstance(x, list) for x in data):
                rows.append(headers)
        else:
            data = [data]
    return data


def _check_table_size(rows: list[Sequence[object]]) -> None:
    cols = max(map(len, rows), default=0)
    if (
        not cols
        or len(rows) > MAX_ROWS
        or cols > MAX_COLS
        or len(rows) * cols > MAX_CELLS
    ):
        raise Invalid("document_too_large")


def table(text: str) -> Rows:
    raw = unfence(text)
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    rows: list[Sequence[object]] = []
    data = _unwrap_rows(data, rows)
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        keys = list(dict.fromkeys(k for r in data for k in r))
        if len(keys) > MAX_COLS or len(keys) * (len(data) + 1) > MAX_CELLS:
            raise Invalid("document_too_large")
        rows = [keys] + [[r.get(k) for k in keys] for r in data]
    elif isinstance(data, list) and data and all(isinstance(x, list) for x in data):
        rows.extend(data)
    elif not rows:
        rows = _text_rows(raw)
    _check_table_size(rows)
    return [[cell_value(v) for v in row] for row in rows]


def cell_value(value: object) -> Cell:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if value is None or isinstance(value, (str, int, float)):
        return value
    raise Invalid("invalid_file")


def csv_file(rows: Rows, delimiter: str) -> bytes:
    def safe(value: Cell) -> Cell:
        if isinstance(value, str) and (
            value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
            or value.startswith(("\t", "\r", "\n"))
        ):
            return "'" + value
        return value

    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=delimiter, quoting=csv.QUOTE_ALL)
    writer.writerows([safe(cell) for cell in row] for row in rows)
    return out.getvalue().encode("utf-8-sig")


def excel_file(rows: Rows, out: io.BytesIO) -> None:
    import xlsxwriter

    # Do not spill plaintext worksheets to a shared temporary directory.
    with xlsxwriter.Workbook(
        out, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
    ) as book:
        sheet = book.add_worksheet("Results")
        normal = book.add_format({"text_wrap": True, "valign": "top"})
        header = book.add_format(
            {"bold": True, "bg_color": "#096655", "font_color": "white"}
        )
        widths: dict[int, int] = {}
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                if len(str(value)) > 32767:
                    raise Invalid("document_too_large")
                style = normal if i else header
                if isinstance(value, str):
                    sheet.write_string(i, j, value, style)
                else:
                    sheet.write(i, j, value, style)
                widths[j] = max(widths.get(j, 12), min(64, len(str(value)) + 3))
        for column, width in widths.items():
            sheet.set_column(column, column, width)
        sheet.freeze_panes(1, 0)
        sheet.autofilter(0, 0, len(rows) - 1, len(widths) - 1)
        sheet.set_row(0, 22)


def blocks(text: str) -> Iterator[tuple[int, str]]:
    for line in text.splitlines():
        if not line.strip():
            continue
        if heading := re.match(r"^(#{1,6})\s+(.+)", line):
            yield min(3, len(heading[1])), heading[2]
        elif bullet := re.match(r"^\s*[-*]\s+(.+)", line):
            yield -1, bullet[1]
        else:
            yield 0, line


def inline(text: str) -> Iterator[tuple[str, bool]]:
    """Preserve plain strings and bold spans without allowing arbitrary markup."""
    start = 0
    for match in re.finditer(r"\*\*([^*\n]+)\*\*", text):
        if match.start() > start:
            yield text[start : match.start()], False
        yield match[1], True
        start = match.end()
    if start < len(text):
        yield text[start:], False


def docx_file(text: str, out: io.BytesIO) -> None:
    from docx import Document

    doc = Document()
    doc.core_properties.author = "AI Gateway"
    for level, line in blocks(text):
        if level > 0:
            paragraph = doc.add_heading(level=level)
        else:
            style = "List Bullet" if level < 0 else "Normal"
            paragraph = doc.add_paragraph(style=style)
        for value, strong in inline(line):
            run = paragraph.add_run(value)
            if strong:
                run.bold = True
    doc.save(out)


def pdf_file(text: str, out: io.BytesIO) -> None:
    from pathlib import Path

    import reportlab
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    for name, system, bundled in (
        ("Body", "DejaVuSans.ttf", "Vera.ttf"),
        ("Heading", "DejaVuSans-Bold.ttf", "VeraBd.ttf"),
    ):
        font = next(
            (
                p
                for p in [
                    Path("/usr/share/fonts/dejavu") / system,
                    Path("/usr/share/fonts/truetype/dejavu") / system,
                ]
                if p.exists()
            ),
            Path(reportlab.__file__).parent / "fonts" / bundled,
        )
        pdfmetrics.registerFont(TTFont(name, str(font)))
    styles = {
        i: ParagraphStyle(
            str(i),
            fontName="Heading" if i > 0 else "Body",
            fontSize=sz,
            leading=sz * 1.46,
            spaceBefore=8 if i > 0 else 0,
            spaceAfter=6,
            leftIndent=10 if i < 0 else 0,
            textColor=HexColor("#124C43" if i > 0 else "#1C2827"),
        )
        for i, sz in [(-1, 11), (0, 11), (1, 20), (2, 16), (3, 13)]
    }
    pdfmetrics.registerFontFamily("Body", normal="Body", bold="Heading")
    pdfmetrics.registerFontFamily("Heading", normal="Heading", bold="Heading")
    items: list[Flowable] = []
    for level, line in blocks(text):
        markup = "".join(
            f"<b>{escape(v)}</b>" if strong else escape(v) for v, strong in inline(line)
        )
        items.append(Paragraph(("• " if level < 0 else "") + markup, styles[level]))

    def footer(canvas: "Canvas", doc: "SimpleDocTemplate") -> None:
        if doc.page > MAX_PAGES:
            raise Invalid("document_too_large")
        canvas.setFont("Body", 9)
        canvas.drawRightString(A4[0] - 52, 32, str(doc.page))

    doc = SimpleDocTemplate(
        out,
        pagesize=A4,
        topMargin=52,
        bottomMargin=52,
        leftMargin=52,
        rightMargin=52,
        author="AI Gateway",
        title="Response",
    )
    doc.build(items, onFirstPage=footer, onLaterPages=footer)


def export(ext: str, text: str) -> bytes:
    text = text_limit(text)
    if ext in ("txt", "md"):
        return text.encode()
    if ext == "json":
        try:
            return json.dumps(
                json.loads(unfence(text)), ensure_ascii=False, indent=2, allow_nan=False
            ).encode()
        except ValueError:
            raise Invalid("invalid_json_output") from None
    if ext in ("csv", "tsv"):
        return csv_file(table(text), "," if ext == "csv" else "\t")
    out = io.BytesIO()
    if ext == "xlsx":
        excel_file(table(text), out)
    elif ext == "pdf":
        pdf_file(text, out)
    elif ext == "docx":
        docx_file(text, out)
    else:
        raise Invalid("unsupported_output_format")
    return out.getvalue()


def _extract_parts(files: list[tuple[str, str]]) -> list[str | None]:
    parts = []
    size = 0
    for ext, content in files:
        item = extract(ext, content)
        size += len((item or "").encode())
        if size > MAX_TEXT:
            raise Invalid("document_too_large")
        parts.append(item)
    return parts


def _image_format(raw: bytes) -> str:
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "webp"
    return "png"


def _provider_image(request: ImageRequest) -> ImageResult:
    raw = base64.b64decode(request["data"], validate=True)
    if not raw or len(raw) > 6 * 1024**2:
        raise Invalid("invalid_provider_file")
    ext = request.get("expected")
    if not ext:
        ext = _image_format(raw)
    if ext == "svg":
        width, height = check_svg(raw)
        if request["size"] != "auto" and request["size"] != f"{width:g}x{height:g}":
            raise Invalid("image_size_mismatch")
    else:
        (width, height), _ = check_image(
            raw, ext, size=request["size"], still=ext != "gif"
        )
    if ratio := request.get("ratio"):
        w, h = map(float, ratio.split(":"))
        # Aspect-only models round to their own pixel grids.
        if abs(width * h / (height * w) - 1) > 0.05:
            raise Invalid("image_ratio_mismatch")
    image: ImageResult = {"ok": True, "ext": ext}
    if request.get("preserve"):
        image["data"] = preserve_pixels(raw, request["preserve"])
    return image


def main() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (10, 11))
    resource.setrlimit(resource.RLIMIT_AS, (384 * 1024**2, 384 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    try:
        request = json.load(sys.stdin)
        response: ImageInputs | ImageResult | dict[str, object]
        if request["op"] == "extract":
            response = {"parts": _extract_parts(request["files"])}
        elif request["op"] == "check_image_inputs":
            response = check_image_inputs(
                request["files"], request.get("mask"), request.get("preserve", False)
            )
        elif request["op"] == "check_image":
            response = _provider_image(request)
        elif request["op"] == "check_video":
            check_video(
                base64.b64decode(request["data"], validate=True),
                animation=request["options"],
            )
            response = {"ok": True}
        elif request["op"] == "export":
            value = export(request["format"], request["text"])
            if len(value) > 5 * 1024**2:
                raise Invalid("document_too_large")
            response = {"data": base64.b64encode(value).decode("ascii")}
        else:
            raise Invalid("invalid_file")
    except Invalid as e:
        response = {"error": str(e)}
    except MemoryError:
        response = {"error": "document_too_large"}
    except Exception:  # noqa: BLE001 - never return parser exceptions or document content
        response = {"error": "invalid_file"}
    json.dump(response, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
