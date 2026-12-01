"""Extract searchable text from Confluence attachments without retaining the original files."""

from __future__ import annotations

import logging
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

SUPPORTED = {".pdf", ".docx", ".xlsx", ".xlsm", ".xls", ".pptx", ".doc", ".ppt"}
MAX_BYTES = 64 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024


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
        cells.append(f"{column}: {value}")
    return " | ".join(cells)


def _word(data):
    from docx import Document
    from docx.table import Table

    lines = []
    for block in Document(data).iter_inner_content():
        if isinstance(block, Table):
            lines.extend(_row(cell.text for cell in row.cells) for row in block.rows)
        else:
            lines.append(block.text)
    yield "Document", "\n".join(lines)


def _sheets(data, suffix):
    if suffix == ".xls":
        import xlrd

        book = xlrd.open_workbook(file_contents=data.getvalue(), on_demand=True)
        try:
            for sheet in book.sheets():
                yield sheet.name, (sheet.row_values(i) for i in range(sheet.nrows))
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


def _sheet_text(rows):
    headers = ()
    lines = []
    for i, row in enumerate(rows, 1):
        line = _row(row, headers)
        if line:
            lines.append(f"Row {i} | {line}")
            if len(lines) == 1:
                headers = tuple(v if isinstance(v, str) else "" for v in row)
    return "\n".join(lines)


def _slides(data):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    def text(shapes):
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from text(shape.shapes)
            elif shape.has_table:
                for row in shape.table.rows:
                    yield _row(cell.text for cell in row.cells)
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
                    scale = min(3, 3200 / max(image_page.get_size()))
                    bitmap = image_page.render(scale=scale)
                    try:
                        with BytesIO() as png:
                            bitmap.to_pil().save(png, format="PNG")
                            result = subprocess.run(
                                ["tesseract", "stdin", "stdout"], input=png.getvalue(),
                                capture_output=True, timeout=90, check=True,
                            )
                        text = result.stdout.decode("utf-8")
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
            (f"Worksheet {name}", _sheet_text(rows))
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
    parts = [f"## {name}\n\n{body.strip()}" for name, body in sections if body.strip()]
    if not parts:
        logging.getLogger(__name__).warning("Attachment has no extractable text: %s", filename)
    return "\n\n".join(parts)
