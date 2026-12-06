"""Extract searchable text from Confluence attachments without retaining the original files."""

from __future__ import annotations

import csv
import logging
import os
import re
import shutil
import subprocess
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from wiki_inventory import BatchRows, INVENTORY_SECTION

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".heic", ".heif"}
DELIMITERS = {".csv": ",", ".tsv": "\t"}
TEXT_SUFFIXES = {".txt", ".md", ".markdown"}
SUPPORTED = {
    ".pdf", ".docx", ".xlsx", ".xlsm", ".xls", ".pptx", ".doc", ".ppt",
} | IMAGE_SUFFIXES | TEXT_SUFFIXES | DELIMITERS.keys()
MAX_BYTES = 64 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


# Large omics / instrument-trace worksheets are condensed into a searchable dataset summary
# (sheet name, columns, and row count) so users can still locate the file without
# indexing hundreds of thousands of raw numeric rows.
MAX_SHEET_ROWS = _env_int("MAX_ATTACHMENT_SHEET_ROWS", 2000)
MAX_SHEET_CHARS = _env_int("MAX_ATTACHMENT_SHEET_CHARS", 600_000, minimum=1000)
MAX_SHEET_COLS_FULL = _env_int("MAX_ATTACHMENT_SHEET_COLS_FULL", 40)
MAX_SHEET_WIDE_ROWS = _env_int("MAX_ATTACHMENT_SHEET_WIDE_ROWS", 100)
MAX_EXTRACTED_CHARS = _env_int("MAX_ATTACHMENT_CHARS", 600_000, minimum=1000)
MAX_OCR_PAGES = _env_int("MAX_ATTACHMENT_OCR_PAGES", 30)
MAX_ZIP_ENTRIES = _env_int("MAX_ATTACHMENT_ZIP_ENTRIES", 10_000)


def _row(values, headers=()):
    """Keep column positions for sparse tables, including cells with zero values."""
    from openpyxl.utils import get_column_letter

    cells = []
    for i, value in enumerate(values):
        if value is None or not str(value).strip():
            continue
        column = get_column_letter(i + 1)
        if i < len(headers) and headers[i]:
            column += f" ({headers[i]})"
        value = " ".join(str(value).splitlines())
        cells.append(f"{column}: {value}")
    return " | ".join(cells)


def _word(data):
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.table import Table
    from PIL import UnidentifiedImageError

    lines = []
    document = Document(data)
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            lines.extend(_table_lines([cell.text for cell in row.cells] for row in block.rows))
        else:
            lines.append(block.text)
    text = "\n".join(lines)
    yield "Document", text
    if not text.strip() and shutil.which("tesseract"):
        seen_parts = set()
        ocr_used = 0
        image_index = 0
        for rel in document.part.rels.values():
            if rel.reltype != RELATIONSHIP_TYPE.IMAGE or rel.is_external:
                continue
            part = rel.target_part
            part_key = str(getattr(part, "partname", id(part)))
            if part_key in seen_parts:
                continue
            seen_parts.add(part_key)
            if ocr_used >= MAX_OCR_PAGES:
                logging.getLogger(__name__).warning("Word OCR capped at %d image(s).", MAX_OCR_PAGES)
                break
            image_index += 1
            try:
                remaining = MAX_OCR_PAGES - ocr_used
                for name, body in _image_pages(BytesIO(part.blob), max_frames=remaining):
                    ocr_used += 1
                    yield f"Embedded image {image_index} ({name.lower()})", body
                    if ocr_used >= MAX_OCR_PAGES:
                        break
            except (UnidentifiedImageError, OSError, subprocess.SubprocessError) as exc:
                logging.getLogger(__name__).warning("Skipping unreadable Word embedded image %d: %s", image_index, type(exc).__name__)
                continue


def _xls_row(sheet, row_index, datemode):
    import xlrd

    row = []
    for cell in sheet.row(row_index):
        value = cell.value
        if cell.ctype == xlrd.XL_CELL_DATE:
            when = xlrd.xldate_as_datetime(value, datemode)
            value = when.date().isoformat() if when.time().isoformat() == "00:00:00" else when.isoformat(" ")
        elif cell.ctype == xlrd.XL_CELL_NUMBER and value.is_integer():
            value = int(value)
        row.append(value)
    return row


def _sheets(data, suffix):
    if suffix == ".xls":
        import xlrd

        try:
            book = xlrd.open_workbook(file_contents=data.getvalue(), on_demand=True)
        except IndexError:
            from python_calamine import CalamineWorkbook

            data.seek(0)
            with CalamineWorkbook.from_filelike(data) as recovered:
                for name in recovered.sheet_names:
                    yield name, recovered.get_sheet_by_name(name).iter_rows()
            return
        try:
            for sheet in book.sheets():
                yield sheet.name, (_xls_row(sheet, i, book.datemode) for i in range(sheet.nrows))
        finally:
            book.release_resources()
    else:
        from openpyxl import load_workbook

        book = load_workbook(data, read_only=True, data_only=True)
        try:
            for sheet in book.worksheets:
                sheet.reset_dimensions()
                yield sheet.title, sheet.values
        finally:
            book.close()


def _table_lines(rows, numbered=False):
    headers = ()
    single_header = ()
    for i, row in enumerate(rows, 1):
        occupied = sum(v is not None and bool(str(v).strip()) for v in row)
        line = _row(row, headers or (single_header if occupied == 1 else ()))
        if not line:
            continue
        yield f"Row {i} | {line}" if numbered else line
        if not headers:
            labels = tuple("" if v is None else " ".join(str(v).split()) for v in row)
            if occupied >= 2:
                headers = labels
            elif not single_header:
                single_header = labels


def _sheet_markdown(
    rows,
    *,
    max_rows: int | None = None,
    max_chars: int | None = None,
    wide_cols: int | None = None,
    wide_rows: int | None = None,
    batch_rows: BatchRows | None = None,
):
    """Render a worksheet in full when bounded, or as a searchable dataset summary when oversized."""
    row_cap = MAX_SHEET_ROWS if max_rows is None else max_rows
    char_cap = MAX_SHEET_CHARS if max_chars is None else max_chars
    col_cap = MAX_SHEET_COLS_FULL if wide_cols is None else wide_cols
    wide_row_cap = MAX_SHEET_WIDE_ROWS if wide_rows is None else wide_rows

    headers = ()
    single_header = ()
    lines = []
    summary_headers = ()
    total_chars = 0
    non_empty_rows = 0
    max_occupied_cols = 0
    summarized = False

    for i, row in enumerate(rows, 1):
        if batch_rows is not None:
            batch_rows.add(i, row)
        occupied = sum(v is not None and bool(str(v).strip()) for v in row)
        if not occupied:
            continue
        non_empty_rows += 1
        if occupied > max_occupied_cols:
            max_occupied_cols = occupied

        active_headers = headers or (single_header if occupied == 1 else ())
        if not headers:
            labels = tuple("" if v is None else " ".join(str(v).split()) for v in row)
            if occupied >= 2:
                headers = labels
                # A numeric first row is data, even if a legacy parser returns it as text.
                occupied_cells = [v for v in row if v is not None and str(v).strip()]
                if all(isinstance(v, str) and not _looks_numeric(v) for v in occupied_cells):
                    summary_headers = headers
            elif not single_header:
                single_header = labels

        if summarized:
            continue

        line_body = _row(row, active_headers)
        if not line_body:
            continue
        formatted = f"Row {i} | {line_body}"
        total_chars += len(formatted) + 1
        if (
            non_empty_rows > row_cap
            or total_chars > char_cap
            or (max_occupied_cols > col_cap and non_empty_rows > wide_row_cap)
        ):
            summarized = True
            lines.clear()
            continue

        lines.append(formatted)

    if not non_empty_rows:
        return ""
    if not summarized:
        return "\n".join(lines)

    header_labels = [h for h in summary_headers if h]
    summary = [
        f"Dataset summary: large worksheet ({non_empty_rows} non-empty rows, up to {max_occupied_cols} populated columns; raw rows omitted from full-text index).",
    ]
    if header_labels:
        cols_preview = ", ".join(header_labels[:50])
        if len(header_labels) > 50:
            cols_preview += f", ... (+{len(header_labels) - 50} more columns)"
        summary.append(f"Columns: {cols_preview}")
    summary.append("Open the linked attachment on the wiki to view the full dataset.")
    return "\n".join(summary)


def _looks_numeric(value: str) -> bool:
    try:
        float(value.strip().strip("$£€%").replace(",", ""))
    except ValueError:
        return False
    return True


def _decode_text(content: bytes) -> str:
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf-16")
    if b"\x00" in content:
        raise ValueError("Text attachment contains binary bytes")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252")


def _slides(data):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    def text(shapes):
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from text(shape.shapes)
            elif shape.has_table:
                yield from _table_lines([cell.text for cell in row.cells] for row in shape.table.rows)
            elif shape.has_text_frame:
                yield shape.text

    for i, slide in enumerate(Presentation(data).slides, 1):
        yield f"Slide {i}", "\n".join(text(slide.shapes))


def _ocr_image(image):
    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("Tesseract is required for image attachments")
    with BytesIO() as png:
        image.save(png, format="PNG")
        result = subprocess.run([exe, "stdin", "stdout"], input=png.getvalue(),
                                capture_output=True, timeout=90, check=True)
    return result.stdout.decode("utf-8", errors="replace")


def _image_pages(data, *, max_frames: int = MAX_OCR_PAGES):
    from PIL import Image, ImageSequence, UnidentifiedImageError

    pixel_limit = Image.MAX_IMAGE_PIXELS or 89_478_485
    try:
        image = Image.open(data)
    except UnidentifiedImageError as img_err:
        try:
            from pillow_heif import is_supported, open_heif
        except ImportError:
            raise img_err from None

        data.seek(0)
        if not is_supported(data):
            raise
        data.seek(0)
        for i, frame in enumerate(open_heif(data), 1):
            if i > max_frames:
                logging.getLogger(__name__).warning("HEIF OCR capped at %d frame(s).", max_frames)
                break
            width, height = frame.size
            if width * height > pixel_limit:
                raise Image.DecompressionBombError("HEIF frame exceeds the decoder pixel limit")
            with frame.to_pillow() as image:
                yield f"Image page {i}", _ocr_frame(image)
        return

    with image:
        for i, frame in enumerate(ImageSequence.Iterator(image), 1):
            if i > max_frames:
                logging.getLogger(__name__).warning("Image OCR capped at %d frame(s).", max_frames)
                break
            yield f"Image page {i}", _ocr_frame(frame)


def _ocr_frame(frame):
    from PIL import ImageOps

    with ImageOps.exif_transpose(frame) as upright:
        with upright.convert("RGB") as rgb:
            rgb.thumbnail((3200, 3200))
            return _ocr_image(rgb)


def _pdf_pages(data):
    from pypdf import PdfReader

    reader = PdfReader(data)
    renderer = None
    ocr_pages = 0
    try:
        for i, page in enumerate(reader.pages):
            text = page.extract_text() or ""
            if not text.strip() and shutil.which("tesseract") and ocr_pages < MAX_OCR_PAGES:
                import pypdfium2

                if renderer is None:
                    renderer = pypdfium2.PdfDocument(data.getvalue())
                image_page = renderer[i]
                try:
                    # Bound the rendered image even for large-format page sizes.
                    scale = min(3, 3200 / max(1, *image_page.get_size()))
                    bitmap = image_page.render(scale=scale)
                    try:
                        with bitmap.to_pil() as image:
                            text = _ocr_image(image)
                            ocr_pages += 1
                    finally:
                        bitmap.close()
                finally:
                    image_page.close()
            if not text.strip():
                logging.getLogger(__name__).warning("PDF page %d has no extractable text", i + 1)
            yield f"Page {i + 1}", text
    finally:
        if renderer is not None:
            renderer.close()


def _sheet_sections(sheets, inventory):
    for name, rows in sheets:
        batches = BatchRows() if inventory else None
        text = _sheet_markdown(rows, batch_rows=batches)
        if batches and batches.lines:
            yield f"{INVENTORY_SECTION}{name}", "\n\n".join(batches.lines)
        yield name, text


def extract_sections(filename, content, *, inventory=False):
    """Return Markdown sections with a citable page, sheet, or slide label."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        return ""
    if len(content) > MAX_BYTES:
        raise ValueError("attachment exceeds the download limit")
    data = BytesIO(content)
    if suffix in {".docx", ".xlsx", ".xlsm", ".pptx"}:
        with ZipFile(data) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ValueError("Office attachment exceeds the ZIP entry limit")
            if sum(info.file_size for info in infos) > MAX_EXPANDED:
                raise ValueError("Office attachment exceeds the expanded size limit")
        data.seek(0)
    if suffix in TEXT_SUFFIXES:
        sections = [("Document", _decode_text(content))]
    elif suffix in DELIMITERS:
        rows = csv.reader(StringIO(_decode_text(content), newline=""), delimiter=DELIMITERS[suffix])
        sections = _sheet_sections([("Table", rows)], inventory)
    elif suffix in IMAGE_SUFFIXES:
        sections = _image_pages(data)
    elif suffix == ".pdf":
        sections = _pdf_pages(data)
    elif suffix == ".docx":
        sections = _word(data)
    elif suffix == ".pptx":
        sections = _slides(data)
    elif suffix in {".xls", ".xlsx", ".xlsm"}:
        sections = _sheet_sections(((f"Worksheet {name}", rows) for name, rows in _sheets(data, suffix)), inventory)
    else:
        tool = "antiword" if suffix == ".doc" else "catppt"
        executable = shutil.which(tool)
        textutil_exe = shutil.which("textutil") if suffix == ".doc" else None
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / ("input" + suffix)
            path.write_bytes(content)
            if executable:
                args = [executable, str(path)]
            elif textutil_exe:
                args = [textutil_exe, "-convert", "txt", "-stdout", "-format", "doc", str(path)]
            else:
                raise RuntimeError(f"{tool} is required to read {suffix} attachments")
            result = subprocess.run(args, capture_output=True, timeout=90, check=True)
            sections = [("Document", result.stdout.decode("utf-8", errors="replace"))]
    parts = []
    total_chars = 0
    truncated = False
    for name, body in sections:
        if body.strip():
            # Section headings come from the converter; preserve heading-like source lines as text.
            content_body = re.sub(r"(?m)^(?=#{1,6}\s)", lambda _: "\\", "\n".join(body.strip().splitlines()))
            part = f"## {' '.join(name.split())}\n\n{content_body}"
            remaining = MAX_EXTRACTED_CHARS - total_chars
            if remaining <= 0:
                truncated = True
                break
            if len(part) > remaining:
                if name.startswith(INVENTORY_SECTION):
                    # Separators follow complete records, including any recorded restriction.
                    cutoff = part.rfind("\n\n", 0, remaining + 2)
                    if cutoff > part.find("\n\n"):
                        parts.append(part[:cutoff])
                else:
                    parts.append(part[:remaining].rstrip())
                truncated = True
                break
            parts.append(part)
            total_chars += len(part) + 2
    if truncated:
        parts.append(
            f"[Truncated at {MAX_EXTRACTED_CHARS:,} characters — open the linked attachment on the wiki for the full document.]"
        )
    if not parts:
        logging.getLogger(__name__).warning("Attachment has no extractable text: %s", filename)
    return "\n\n".join(parts)
