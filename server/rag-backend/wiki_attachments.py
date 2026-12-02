"""Extract searchable text from Confluence attachments without retaining the original files."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

SUPPORTED = {".pdf", ".docx", ".xlsx", ".xlsm", ".xls", ".pptx", ".doc", ".ppt"}
MAX_BYTES = 64 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


# Large omics / instrument-trace worksheets are condensed into a searchable dataset summary
# (sheet name, columns, row count, and sample rows) so users can still locate the file without
# indexing hundreds of thousands of raw numeric rows.
MAX_SHEET_ROWS = _env_int("MAX_ATTACHMENT_SHEET_ROWS", 2000)
MAX_SHEET_CHARS = _env_int("MAX_ATTACHMENT_SHEET_CHARS", 600_000, minimum=1000)
MAX_SHEET_COLS_FULL = _env_int("MAX_ATTACHMENT_SHEET_COLS_FULL", 40)
MAX_SHEET_WIDE_ROWS = _env_int("MAX_ATTACHMENT_SHEET_WIDE_ROWS", 100)
SUMMARY_PREVIEW_ROWS = 20
SUMMARY_PREVIEW_LINE_CHARS = 500
MAX_EXTRACTED_CHARS = _env_int("MAX_ATTACHMENT_CHARS", 600_000, minimum=1000)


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
    from docx.table import Table

    lines = []
    for block in Document(data).iter_inner_content():
        if isinstance(block, Table):
            lines.extend(_table_lines([cell.text for cell in row.cells] for row in block.rows))
        else:
            lines.append(block.text)
    yield "Document", "\n".join(lines)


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

        book = xlrd.open_workbook(file_contents=data.getvalue(), on_demand=True)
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
    preview_rows: int = SUMMARY_PREVIEW_ROWS,
):
    """Render a worksheet in full when bounded, or as a searchable dataset summary when oversized."""
    row_cap = MAX_SHEET_ROWS if max_rows is None else max_rows
    char_cap = MAX_SHEET_CHARS if max_chars is None else max_chars
    col_cap = MAX_SHEET_COLS_FULL if wide_cols is None else wide_cols
    wide_row_cap = MAX_SHEET_WIDE_ROWS if wide_rows is None else wide_rows

    headers = ()
    single_header = ()
    lines = []
    preview = []
    total_chars = 0
    non_empty_rows = 0
    max_occupied_cols = 0
    summarized = False

    for i, row in enumerate(rows, 1):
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
            elif not single_header:
                single_header = labels

        if summarized:
            continue

        line_body = _row(row, active_headers)
        if not line_body:
            continue
        formatted = f"Row {i} | {line_body}"
        if len(preview) < preview_rows:
            preview.append(
                formatted[:SUMMARY_PREVIEW_LINE_CHARS] + " ..."
                if len(formatted) > SUMMARY_PREVIEW_LINE_CHARS
                else formatted
            )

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

    header_labels = [h for h in (headers or single_header) if h]
    summary = [
        f"Dataset summary: large worksheet ({non_empty_rows} non-empty rows, up to {max_occupied_cols} populated columns; raw rows omitted from full-text index).",
    ]
    if header_labels:
        cols_preview = ", ".join(header_labels[:50])
        if len(header_labels) > 50:
            cols_preview += f", ... (+{len(header_labels) - 50} more columns)"
        summary.append(f"Columns: {cols_preview}")
    if preview:
        summary.append("Sample rows:")
        summary.extend(preview)
        omitted = max(0, non_empty_rows - len(preview))
        if omitted:
            summary.append(
                f"[{omitted} remaining rows omitted — open the linked attachment on the wiki to view the full dataset.]"
            )
    return "\n".join(summary)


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


def _pdf_pages(data):
    from pypdf import PdfReader

    reader = PdfReader(data)
    renderer = None
    try:
        for i, page in enumerate(reader.pages):
            text = page.extract_text() or ""
            if not text.strip() and shutil.which("tesseract"):
                import pypdfium2

                if renderer is None:
                    renderer = pypdfium2.PdfDocument(data.getvalue())
                image_page = renderer[i]
                try:
                    # Bound the rendered image even for large-format page sizes.
                    scale = min(3, 3200 / max(1, *image_page.get_size()))
                    bitmap = image_page.render(scale=scale)
                    try:
                        with BytesIO() as png:
                            bitmap.to_pil().save(png, format="PNG")
                            result = subprocess.run(
                                ["tesseract", "stdin", "stdout"], input=png.getvalue(),
                                capture_output=True, timeout=90, check=True,
                            )
                        text = result.stdout.decode("utf-8", errors="replace")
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


def extract_sections(filename, content):
    """Return Markdown sections with a citable page, sheet, or slide label."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        return ""
    if len(content) > MAX_BYTES:
        raise ValueError("attachment exceeds the download limit")
    data = BytesIO(content)
    if suffix in {".docx", ".xlsx", ".xlsm", ".pptx"}:
        with ZipFile(data) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_EXPANDED:
                raise ValueError("Office attachment exceeds the expanded size limit")
        data.seek(0)
    if suffix == ".pdf":
        sections = _pdf_pages(data)
    elif suffix == ".docx":
        sections = _word(data)
    elif suffix == ".pptx":
        sections = _slides(data)
    elif suffix in {".xls", ".xlsx", ".xlsm"}:
        sections = (
            (f"Worksheet {name}", _sheet_markdown(rows))
            for name, rows in _sheets(data, suffix)
        )
    else:
        tool = "antiword" if suffix == ".doc" else "catppt"
        executable = shutil.which(tool)
        if not executable:
            raise RuntimeError(f"{tool} is required to read {suffix} attachments")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / ("input" + suffix)
            path.write_bytes(content)
            result = subprocess.run([executable, str(path)], capture_output=True, timeout=90, check=True)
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
                parts.append(part[:remaining].rstrip())
                total_chars = MAX_EXTRACTED_CHARS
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
